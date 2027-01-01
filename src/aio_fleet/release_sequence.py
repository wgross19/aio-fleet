"""One owner decision for an exact publication and its delivery.

No dispatcher entry point. The adapter also requires every existing gate.
A plan is inert data, even with a correct hash. Reconcile one effect per
short-lived job, always from the remote ledger and verified public state.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from aio_fleet import production_publish as publish
from aio_fleet import release_catalog as catalog
from aio_fleet import release_chain as chain
from aio_fleet import release_dispatch as dispatch
from aio_fleet import release_gate as guard
from aio_fleet import release_listing as listing
from aio_fleet import release_readback as public
from aio_fleet.evidence_store import EvidenceStore
from aio_fleet.field_evidence import GB_RESERVATION
from aio_fleet.hosted_receipts import positive
from aio_fleet.journal import transaction
from aio_fleet.promotion import Hold
from aio_fleet.public_release import SHA
from aio_fleet.qualified_transfer import digest
from aio_fleet.release_build import STORAGE
from aio_fleet.release_feed import PendingScan
from aio_fleet.release_owner import REPOSITORY, WORKFLOW
from aio_fleet.upstream import http_json

EFFECTS = [
    "promote",
    "verify-smoke",
    "release",
    "catalog-pr",
    "merge-catalog",
    "finish",
]


def require(ok):
    if not ok:
        raise Hold("Publication scope or protected state changed")


def instant(value):
    try:
        result = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        raise Hold("Missing verified publication timestamp") from None
    require(result.tzinfo is not None)
    return result


def deadlines(completed, measured):
    """Proposed delegation ceiling. Actual ZIP availability and field gates still apply."""
    start = instant(completed)
    when = instant(measured)
    require(start <= when)
    end = start + timedelta(days=STORAGE["retention_days"])
    return {
        "measured": measured,
        "promote_by": min(end, when + timedelta(hours=72)).isoformat(),
        "resume_before": end.isoformat(),
    }


def scope(ledger, doc, fleet, run, key, report, row, base, changes):
    entry, source = publish.source_record(ledger, doc, key)
    state = source["state"]
    repo = ledger.repo
    require(
        key != GB_RESERVATION
        and doc["channels"][repo.name]["route"] == "sealed"
        and SHA.fullmatch(fleet)
        and SHA.fullmatch(base)
        and positive(run) > positive(row["build"])
        and row["app"] == repo.name
        and row["reservation"] == key
        and row["source"] == transaction(source)
        and row["fleet"] == fleet
        and row["report"] == transaction(report)
        and row["index"] == report["index"]
        and report["source"] == state["main_sha"]
        and report["version"] == state["version"]
        and report["reservation"] == key
        and repo.name + ".xml" in changes
        and set(changes) <= set(state["catalog_assets"])
    )
    return {
        "purpose": "fleet-publication-v2",
        "effects": list(EFFECTS),
        "window": deadlines(row["issuer"]["completed"], report["measured_at"]),
        "app": repo.name,
        "reservation": key,
        "head": ledger.head,
        "fleet": fleet,
        "run": positive(run),
        "policy": transaction(doc),
        "source": transaction(source),
        "commit": state["main_sha"],
        "version": state["version"],
        "previous": source["previous"],
        "index": row["index"],
        "receipt": transaction(row),
        "report": row["report"],
        "build": row["build"],
        "destinations": list(public.REGISTRIES),
        "release": transaction(listing.expected(repo, entry, state)),
        "catalog": {
            "base": base,
            "changes": changes,
            "assets": state["catalog_assets"],
        },
    }


def prepare(ledger, doc, fleet, run, key, report):
    """Only from the original unused source reservation, before asking for approval."""
    require(
        not ledger.data.get("writer")
        and ledger.head == ledger._remote()
        and set(ledger.data["active"]["records"]) == {"source"}
        and not ledger.data["active"]["image"]
        and not ledger.data["active"]["verified"]
    )
    publish.refresh(ledger, doc, key)
    with TemporaryDirectory() as tmp:
        row = publish.receipt(
            EvidenceStore(Path(tmp) / "review"), ledger, doc, fleet, key, report
        )
    state = ledger.data["active"]["records"]["source"]["state"]
    base = chain.tip(chain.CATALOG)
    catalog.protection(base)
    changes = {k: digest(v) for k, v in catalog.edits(ledger.repo, state, base).items()}
    result = scope(ledger, doc, fleet, run, key, report, row, base, changes)
    require(ledger.head == ledger._remote() and base == chain.tip(chain.CATALOG))
    return result


def summary(ledger, report, plan):
    cat = plan["catalog"]
    return "\n".join(
        [
            dispatch.review_summary(ledger, report, plan["receipt"]),
            "### Scope of the owner decision",
            "Promote, verify both public pulls, create the exact GitHub release, sync and merge the validated catalog change, then close after the primary scan.",
            f"- Fleet `{plan['fleet']}` • run `{plan['run']}`",
            f"- Start promotion by `{plan['window']['promote_by']}`. Automatic continuation stops before `{plan['window']['resume_before']}`.",
            f"- Release metadata `{plan['release']}` • catalog base `{cat['base']}`",
            *[f"- `{k}` • `{v}`" for k, v in sorted(cat["changes"].items())],
            "Excludes source changes, recovery of stopped writers, rollbacks, new candidates and archive administration.",
            f"Owner approval comment `approve {transaction(plan)}`",
        ]
    )


def trusted_run(row, fleet, workflow):
    require(
        row["head_sha"] == fleet
        and row["path"] == workflow
        and row["head_branch"] == "main"
        and row["event"] == "workflow_dispatch"
        and positive(row["run_attempt"]) == 1
        and all(
            row[k]["id"] == guard.FLEET_ID and row[k]["full_name"] == REPOSITORY
            for k in ("repository", "head_repository")
        )
        and all(
            row[k]["id"] == guard.OWNER and row[k]["login"] == "wgross19"
            for k in ("actor", "triggering_actor")
        )
    )


def decision(plan, read=http_json):
    """A live native environment review binds a digest without issuing a bearer token."""
    run = positive(plan["run"])
    root = chain.github(REPOSITORY) + f"/actions/runs/{run}"
    row = read(root)
    trusted_run(row, plan["fleet"], WORKFLOW)
    workflow = read(
        chain.github(REPOSITORY) + "/actions/workflows/" + Path(WORKFLOW).name
    )
    window = plan["window"]
    now = publish.current_time()
    created = instant(row["created_at"])
    require(
        isinstance(window, dict)
        and positive(row["id"]) == run
        and row["display_title"] == f"promote / {plan['app']} / {plan['reservation']}"
        and workflow["state"] == "active"
        and workflow["path"] == WORKFLOW
        and positive(workflow["id"]) == row["workflow_id"]
        and (row["status"], row["conclusion"])
        in {("in_progress", None), ("completed", "success")}
        and instant(window["measured"])
        <= created
        <= now
        < instant(window["resume_before"])
        and created <= instant(window["promote_by"])
    )
    # Verify the exact response once. A second query could see a different review.
    reviews = read(root + "/approvals")
    guard.environment(
        "registry-publish",
        guard.REGISTRY,
        run,
        lambda url: reviews if url == root + "/approvals" else read(url),
    )
    approvals = [
        r for r in reviews if any(e["id"] == guard.REGISTRY for e in r["environments"])
    ]
    require(
        len(approvals) == 1
        and len(approvals[0]["environments"]) == 1
        and approvals[0].get("comment") == "approve " + transaction(plan)
    )


@dataclass(frozen=True)
class Next:
    operation: str
    pin: str = ""
    smoke: int | None = None
    catalog: int | None = None


def smoke_request(plan):
    """Arguments for the existing isolated public-pull workflow. No dispatch authority."""
    return {
        "workflow": guard.SMOKE,
        "ref": "main",
        "inputs": {"app": plan["app"], "reservation": plan["reservation"]},
    }


def discover_smoke(plan, read=http_json):
    """A title locates possible runs. Only verified jobs and receipts can bind one."""
    require(SHA.fullmatch(plan["fleet"]))
    path = chain.github(REPOSITORY) + "/actions/workflows/" + Path(guard.SMOKE).name
    page = read(
        path
        + "/runs?event=workflow_dispatch&branch=main&per_page=100&head_sha="
        + plan["fleet"]
    )
    rows = page["workflow_runs"]
    require(len(rows) == page["total_count"] and len(rows) <= 100)
    title = f"Public pulls / {plan['app']} / {plan['reservation']}"
    found = [r for r in rows if r["display_title"] == title]
    if not found:
        return Next("request-smoke", transaction(smoke_request(plan)))
    require(len(found) == 1)
    row = found[0]
    trusted_run(row, plan["fleet"], guard.SMOKE)
    run = positive(row["id"])
    require(run > positive(plan["run"]))
    if row["status"] in ("queued", "in_progress", "pending", "waiting", "requested"):
        require(row["conclusion"] is None)
        return Next("await-smoke", smoke=run)
    require((row["status"], row["conclusion"]) == ("completed", "success"))
    return Next("verify-smoke", smoke=run)


def validating(sha, read):
    """Only an observed, unambiguous running catalog validator is ordinary lag."""
    rows = read(
        catalog.ROOT
        + "/commits/"
        + chain.oid(sha)
        + "/check-runs?filter=latest&per_page=100"
    )
    checks = [c for c in rows["check_runs"] if c["name"] == "validate-catalog"]
    require(len(rows["check_runs"]) == rows["total_count"] and len(checks) == 1)
    check = checks[0]
    require(check["app"]["id"] == catalog.api.ACTIONS and check["head_sha"] == sha)
    if check["status"] in ("queued", "pending", "in_progress", "waiting", "requested"):
        require(check["conclusion"] is None)
        return True
    require((check["status"], check["conclusion"]) == ("completed", "success"))
    # This is a scheduling hint. catalog.inspect checks signed trees, both
    # Actions workflows, validator revision, steps, runner and asset bytes.
    return False


def proposal(plan, read=http_json):
    base = plan["catalog"]["base"]
    branch = catalog.api.branch(
        catalog.branch_key(plan["reservation"], base), "catalog"
    )
    rows = read(
        catalog.ROOT + "/pulls?state=all&head=wgross19:" + branch + "&base=main"
    )
    if not rows:
        return "catalog-pr", None
    require(len(rows) == 1)
    row = rows[0]
    require(row["head"]["ref"] == branch and row["base"]["sha"] == base)
    number = positive(row["number"])
    if row["state"] == "open" and row["merged_at"] is None:
        require(chain.tip(chain.CATALOG, read) == base)
        return (
            "await-catalog-pr"
            if validating(row["head"]["sha"], read)
            else "merge-catalog"
        ), number
    require(row["state"] == "closed" and row["merged_at"])
    return (
        "await-catalog-push" if validating(row["merge_commit_sha"], read) else "finish"
    ), number


def request(plan, step, report=None):
    return dispatch.Request(
        plan["app"],
        step.operation,
        plan["reservation"],
        "",
        None,
        None,
        report,
        step.smoke,
        step.catalog,
    )


def record_stage(records):
    """Identify a contiguous checkpoint without accepting gaps or extra operations."""
    phases = [
        "source",
        "build",
        "evidence",
        "distribution",
        "smoke",
        "github_release",
        "listing",
    ]
    require(bool(records) and set(records) == set(phases[: len(records)]))
    return phases[len(records) - 1]


def reconcile(ledger, doc, plan, report, smoke=None):
    """Never use a caller's phase, check result, tag, PR number or closure flag."""
    key = plan["reservation"]
    require(
        not ledger.data.get("writer")
        and ledger.head == ledger._remote()
        and plan["app"] == ledger.repo.name
        and plan["policy"] == transaction(doc)
        and plan["report"] == transaction(report)
        and plan["effects"] == EFFECTS
        and plan["purpose"] == "fleet-publication-v2"
        and key != GB_RESERVATION
    )
    active = ledger.data["active"]
    if not active:
        last = ledger.data["last"]
        require(
            last["id"] == key
            and ledger.data["floor"] == plan["version"]
            and transaction(last["records"]["evidence"]) == plan["receipt"]
            and last["image"]["index"] == plan["index"]
            and last["image"]["source"] == plan["commit"]
            and transaction(last["records"]["source"]) == plan["source"]
            and last["records"]["listing"]["catalog"]["files"]
            == plan["catalog"]["changes"]
            and last["records"]["listing"]["catalog"]["base"] == plan["catalog"]["base"]
            and last["records"]["listing"]["feed"]
        )
        return Next("closed")
    entry, source = publish.source_record(ledger, doc, key)
    state = source["state"]
    require(
        transaction(source) == plan["source"]
        and state["main_sha"] == plan["commit"]
        and state["version"] == plan["version"]
        and source["previous"] == plan["previous"]
        and plan["catalog"]["assets"] == state["catalog_assets"]
        and transaction(listing.expected(ledger.repo, entry, state)) == plan["release"]
        and plan["destinations"] == list(public.REGISTRIES)
        and plan["index"] == report["index"]
    )
    records = active["records"]
    record_stage(records)
    if "build" not in records:
        require(
            ledger.head == plan["head"]
            and instant(plan["window"]["measured"])
            <= publish.current_time()
            <= instant(plan["window"]["promote_by"])
            and not active["image"]
            and not active["verified"]
        )
    else:
        row = records["build"]["custody"]
        require(
            transaction(row) == plan["receipt"]
            and plan["window"]
            == deadlines(row["issuer"]["completed"], report["measured_at"])
            and row["index"] == plan["index"]
            and row["report"] == plan["report"]
            and row["build"] == plan["build"]
            and row["fleet"] == plan["fleet"]
            and row["source"] == plan["source"]
            and records.get("evidence", row) == row
        )
    if "distribution" not in records:
        require(chain.tip(chain.CATALOG) == plan["catalog"]["base"])
        return Next("promote", plan["receipt"])
    item = public.live(ledger, doc, key)
    require(item["index"] == plan["index"])
    if "smoke" not in records:
        if smoke is None:
            return Next("await-smoke")
        step = Next("verify-smoke", smoke=positive(smoke))
        result = dispatch.public_record(ledger, doc, plan["fleet"], request(plan, step))
        require(result["run"]["id"] > plan["run"])
        return Next(step.operation, transaction(result), smoke)
    require(
        records["smoke"]["run"]["id"] > plan["run"]
        and records["smoke"]["run"]["fleet"] == plan["fleet"]
    )
    op, number = (
        ("release", None) if "github_release" not in records else proposal(plan)
    )
    require("listing" not in records or op == "finish")
    if op in ("await-catalog-pr", "await-catalog-push"):
        return Next(op, catalog=number)
    try:
        proof = listing.prepare(ledger, doc, request(plan, Next(op, catalog=number)))
    except PendingScan:
        if op != "finish":
            raise
        require("listing" not in records)
        return Next("await-scan", catalog=number)
    if "listing" in records:
        recorded = records["listing"]
        require(
            listing.pin("finish", recorded) == listing.pin("finish", proof)
            and recorded["feed"]["updated"] <= proof["feed"]["updated"]
        )
    cat = plan["catalog"]
    if op == "release":
        require(transaction(proof["expected"]) == plan["release"])
    elif op == "catalog-pr":
        require(proof == {"base": cat["base"], "changes": cat["changes"]})
    else:
        pr = proof if op == "merge-catalog" else proof["catalog"]
        require(
            pr["base"] == cat["base"]
            and pr["files"] == cat["changes"]
            and pr["number"] == number
        )
    return Next(op, listing.pin(op, proof), catalog=number)


def resume(repo, plan, report):
    """Plan exactly one next job after a wakeup. This function cannot dispatch or write."""
    doc, fleet, run = guard.gate(repo.name, WORKFLOW, "read")
    require(fleet == plan["fleet"] and run >= positive(plan["run"]))
    dispatch.drained(repo.name)
    decision(plan)
    ledger = dispatch.Ledger(repo)
    step = reconcile(ledger, doc, plan, report)
    if step.operation == "await-smoke":
        step = discover_smoke(plan)
        if step.operation == "verify-smoke":
            step = reconcile(ledger, doc, plan, report, step.smoke)
    require(ledger.head == ledger._remote() and chain.tip(REPOSITORY) == fleet)
    decision(plan)
    return step


def advance(ledger, doc, plan, report, *, role, smoke=None, store=None, expected=None):
    """One scoped effect. Existing workflow/environment checks stay mandatory."""
    require(role in ("registry", "control"))
    app = ledger.repo.name
    purpose = "read" if role == "registry" else "control"
    current, fleet, run = guard.gate(app, WORKFLOW, purpose, approved=True)
    require(
        current == doc
        and fleet == plan["fleet"]
        and (run == plan["run"] if role == "registry" else run >= plan["run"])
    )
    dispatch.drained(app)
    decision(plan)
    step = reconcile(ledger, doc, plan, report, smoke)
    if expected is not None:
        require(expected == step)
    if step.operation not in EFFECTS:
        return step
    require(
        ledger._remote() == ledger.head
        and (role == "registry") == (step.operation == "promote")
    )
    decision(plan)
    if role == "registry":
        require(store is not None)
        publish.publish(
            ledger, doc, fleet, run, plan["reservation"], report, "", step.pin, store
        )
    else:
        require(store is None)
        execute = (
            dispatch.bind_public
            if step.operation == "verify-smoke"
            else listing.execute
        )
        execute(ledger, doc, fleet, run, request(plan, step), step.pin)
    return step


def protected_step(repo, plan, report, expected, *, smoke=None):
    """Adapter for a future reviewed job. Recompute its exact scope before minting keys.

    Never expose this as a workflow input. Pass the step from the read-only job.
    The unchanged native gate will deny a job lacking its own protected role.
    """
    require(expected.operation in EFFECTS)
    promoting = expected.operation == "promote"
    doc, fleet, run = guard.gate(
        repo.name, WORKFLOW, "read" if promoting else "control", approved=True
    )
    require(
        fleet == plan["fleet"]
        and plan["app"] == repo.name
        and transaction(doc) == plan["policy"]
        and (run == plan["run"] if promoting else run >= plan["run"])
    )
    dispatch.drained(repo.name)
    decision(plan)
    require(smoke == expected.smoke and resume(repo, plan, report) == expected)
    store = None
    if promoting:
        store = dispatch.store()
        row = publish.receipt(
            store, dispatch.Ledger(repo), doc, fleet, plan["reservation"], report
        )
        publish.match_approval(row, plan["receipt"])
    decision(plan)
    with dispatch.api.ledger_access(doc):
        return advance(
            dispatch.Ledger(repo),
            doc,
            plan,
            report,
            role="registry" if promoting else "control",
            smoke=smoke,
            store=store,
            expected=expected,
        )
