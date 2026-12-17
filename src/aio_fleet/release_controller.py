"""Protected manual controller for daily selection and signed source changes.

Run preflight without write credentials. Repeat the checks while holding the
remote channel claim. Any ambiguous write is reconciled by reading current
state on a fresh dispatch, never by force pushing or selecting another build.
"""

import re
import time
from datetime import UTC, date, datetime, timedelta
from datetime import time as wall

from aio_fleet import release_api as api
from aio_fleet import release_chain as chain
from aio_fleet import release_origin as origin
from aio_fleet import source_evidence as source
from aio_fleet.daily_release import EASTERN
from aio_fleet.journal import transaction, validate_entry
from aio_fleet.nightly import discover
from aio_fleet.promotion import Hold
from aio_fleet.qualified_transfer import digest
from aio_fleet.release_gate import WORKFLOW, gate
from aio_fleet.release_owner import REPOSITORY, own
from aio_fleet.upstream import http_json, resolve_github_tarball_sha

EDIT = {"source-pr", "release-pr", "merge-source", "merge-release"}
PREPARE = {"bootstrap", "reserve", "bind-source", "recover", *EDIT}


def entry(repo, active, key):
    claim = active["claim"]
    result = {"plan": claim["plan"], "closed": claim["closed"], "id": claim["plan_id"]}
    if (
        active["id"] != key
        or transaction(claim) != key
        or transaction(active["origin"]) != claim["origin"]
        or claim["plan"]["previous"] != active["origin"]["versions"]
        or chain.validate(repo, result) != claim["version"]
        or claim["upstream_sha"] != claim["plan"]["candidate"]["upstream_sha"]
    ):
        raise Hold("Inconsistent active reservation")
    return result


def select(repo, data, now):
    if now.tzinfo is None or data["active"]:
        raise Hold("Existing release or missing timezone")
    local = now.astimezone(EASTERN)
    end = local.date()
    last = date.fromisoformat(data["closed"])
    if last >= end:
        raise Hold("Release clock moved backward")
    if local.time() < wall(0, 37) or last == end - timedelta(days=1):
        return None
    baseline = origin.current(data)
    origin.validate(repo, baseline)
    plan = discover(repo, now, last)
    if plan["previous"] != baseline["versions"] or data["floor"] != plan["previous"][0]:
        raise Hold("Different shipment history")
    plan.update(
        window_start=(last + timedelta(days=1)).isoformat(), window_end=end.isoformat()
    )
    choice = plan["candidate"]
    if choice and repo.name == "fastcrw-aio":
        choice["tarball_sha256"] = resolve_github_tarball_sha(
            plan["upstream"], choice["tag"]
        )
    candidate = {
        "closed": (end - timedelta(days=1)).isoformat(),
        "plan": plan,
        "id": transaction(plan),
    }
    validate_entry(repo.name, candidate)
    if not choice:
        again = discover(repo, now, last)
        again.update(window_start=plan["window_start"], window_end=plan["window_end"])
        if transaction(again) != candidate["id"]:
            raise Hold("Window changed during observation")
        return candidate, None, None
    chain.refresh(repo, candidate)
    base = chain.tip(repo.github_repo)
    failed_sources = {
        item["review"]["source"]
        for item in data.get("retired", {}).values()
        if item["review"]["floor"] == data["floor"]
    }
    if failed_sources:
        # Check both proposals until the next successful shipment.
        if base in failed_sources or chain.preview(repo, candidate)["base"] != base:
            raise Hold("Retired source or changed replacement base")
    else:
        chain.generate(repo, candidate, base, "source")
    if base != chain.tip(repo.github_repo):
        raise Hold("Source changed during selection")
    return candidate, chain.validate(repo, candidate), {**baseline, "base": base}


def title(repo, phase, version):
    return (
        f"chore(deps): update bundled source for {version}"
        if phase == "source"
        else f"chore(release): {repo.name} {version}"
    )


def expected_head(repository, base, edits, head, read=http_json):
    root = chain.github(repository)
    commit = read(root + "/commits/" + chain.oid(head))
    signature = commit["commit"]["verification"]
    if (
        commit["sha"] != head
        or not source.bot(commit["author"])
        or commit["committer"]["login"] != "web-flow"
        or commit["committer"]["id"] != 19864447
        or signature["verified"] is not True
        or signature["reason"] != "valid"
        or [p["sha"] for p in commit["parents"]] != [base]
    ):
        raise Hold("Unsigned or unexpected proposal head")
    _, before = chain.tree(repository, base, read)
    tree_id = commit["commit"]["tree"]["sha"]
    actual, after = chain.tree(repository, tree_id, read)
    if actual != tree_id or before == after:
        raise Hold("Empty or unexpected proposal tree")
    for path, data in edits.items():
        if "/" in path:
            raise Hold("Application changes must be root files")
        before[path] = ("100644", "blob", chain.blob_id(data))
    if before != after:
        raise Hold("Unexpected file, mode or directory changes")


def approved_source(repo, candidate, base, number):
    proposal = chain.proposal(repo, candidate, base, "source", number, merged=True)
    return source.verify_merge(repo, proposal)["merged_sha"]


def inspect(ledger, policy, op, key, first, second):
    """Return verified inputs for one transition. No network writes."""
    repo = ledger.repo
    if op == "bootstrap":
        if ledger.head is not None:
            raise Hold("Existing release ledger")
        history = origin.initial(repo)
        if transaction(history) != policy["channels"][repo.name]["activation"]:
            raise Hold("Unreviewed initial public state")
        return history
    if (
        not ledger.head
        or transaction(ledger.data.get("initial"))
        != policy["channels"][repo.name]["activation"]
    ):
        raise Hold("Incorrect or uninitialized ledger")
    if op == "reserve":
        return select(repo, ledger.data, datetime.now(UTC))
    if op == "recover":
        # Exclude only writer identity, which changes when the fence is claimed.
        return {k: v for k, v in ledger.data.items() if k != "writer"}
    active = ledger.data["active"]
    if not active or op not in EDIT | {"bind-source"} or active.get("records"):
        raise Hold("Unready source operation")
    current = entry(repo, active, key)
    chain.refresh(repo, current)
    baseline = active["origin"]
    origin.validate(repo, baseline)
    base = baseline["base"]
    if op == "bind-source":
        state = chain.collect(repo, current, base, first, second)
        return {**baseline, "state": state}
    phase = "source" if "source" in op else "release"
    if phase == "release":
        base = approved_source(repo, current, base, first)
    if chain.tip(repo.github_repo) != base:
        raise Hold("Application main moved")
    edits = chain.generate(repo, current, base, phase)
    proposal = None
    if op.startswith("merge-"):
        proposal = chain.proposal(
            repo, current, base, phase, first if phase == "source" else second
        )
    return phase, base, edits, title(repo, phase, active["claim"]["version"]), proposal


def review_pin(prepared):
    if isinstance(prepared, tuple) and len(prepared) == 5:
        phase, base, edits, subject, proposal = prepared
        prepared = [
            phase,
            base,
            {k: digest(v) for k, v in edits.items()},
            subject,
            proposal,
        ]
    return transaction(prepared)


def execute(ledger, policy, op, key, first, second, owner, expected):
    repo = ledger.repo
    owner.check()
    prepared = inspect(ledger, policy, op, key, first, second)
    if review_pin(prepared) != expected:
        raise Hold("Approved proposal or daily selection changed")
    owner.check()
    if op == "recover":
        return "Stopped writer retired. All release bindings preserved."
    if op == "reserve":
        if prepared is None:
            return "Window not due"
        record, version, base = prepared
        if version is None:
            ledger._save(
                {**ledger.data, "closed": record["closed"], "empty": record["id"]}
            )
            owner.check()
            return "Verified empty window through " + record["closed"]
        return "Reserved " + owner.reserve(record, version, origin=base)
    if op == "bind-source":
        owner.bind(key, "source", prepared)
        return "Validated application main " + prepared["state"]["main_sha"]
    if op not in EDIT:
        raise Hold("Unexpected preparation request")
    phase, base, edits, subject, proposal = prepared
    name = repo.github_repo
    with api.editor(name, owner.check) as call:
        if proposal is not None:
            sha = api.merge(name, proposal, key, phase, call, subject)
            return (
                "Merged " + sha + ". Verify the separate push check before continuing."
            )
        number, head = api.pull(
            name,
            base,
            key,
            phase,
            edits,
            subject,
            "Prepared from the verified daily selection. The required Fleet check must pass on this exact commit.",
            call,
            lambda sha: expected_head(name, base, edits, sha),
        )
        return f"Prepared {name} PR #{number} at {head}"


class Authority:
    """Recheck Fleet and application tips on each operation and renew all gates."""

    def __init__(self, repo, purpose, policy, fleet, run, app_sha=None):
        self.repo, self.purpose, self.policy, self.fleet, self.run = (
            repo,
            purpose,
            policy,
            fleet,
            run,
        )
        self.app_sha = app_sha
        self.checked = None

    def full(self):
        if gate(self.repo.name, WORKFLOW, self.purpose, approved=True) != (
            self.policy,
            self.fleet,
            self.run,
        ):
            raise Hold("Publisher authorization changed")
        self.checked = time.monotonic()

    def __call__(self):
        if self.checked is None or time.monotonic() - self.checked >= 30:
            self.full()
        return chain.tip(REPOSITORY) == self.fleet and (
            self.app_sha is None or chain.tip(self.repo.github_repo) == self.app_sha
        )


def claim(ledger, authority, recover, *, promotion=None):
    if recover and not re.fullmatch("[0-9a-f]{40}", recover):
        raise Hold("Expected reviewed recovery commit")
    return own(
        ledger,
        run=authority.run,
        attempt=1,
        fleet=authority.fleet,
        authorized=authority,
        recover=recover or None,
        promotion=promotion,
        read_run=lambda n: http_json(chain.github(REPOSITORY) + f"/actions/runs/{n}"),
    )


def control(ledger, policy, fleet, run, op, key, first, second, recover, expected):
    live = Authority(ledger.repo, "control", policy, fleet, run)
    live.full()
    if op == "bootstrap":
        if recover:
            raise Hold("Bootstrap cannot reclaim another writer")
        baseline = inspect(ledger, policy, op, key, first, second)
        if review_pin(baseline) != expected:
            raise Hold("Reviewed bootstrap inventory changed")
        live.full()
        ledger.seed(baseline["floor"], baseline["closed"], initial=baseline)
        return "Verified initial inventory " + ledger.head
    with claim(ledger, live, recover) as owner:
        result = execute(ledger, policy, op, key, first, second, owner, expected)
        live.full()
    return result
