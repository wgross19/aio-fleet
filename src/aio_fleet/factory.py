"""Read-only release tools. Derive every recommendation from Fleet's existing readers."""

import json
import re
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

from aio_fleet import qualification_preview as preview
from aio_fleet import qualification_run as jobs
from aio_fleet import release_listing, release_readback, release_sequence, release_watch
from aio_fleet.evidence_store import _canonical
from aio_fleet.journal import transaction
from aio_fleet.manifest import load_manifest
from aio_fleet.promotion import Hold, verify
from aio_fleet.public_release import (
    COMMON,
    DIGEST,
    SHA,
    STATEFUL,
    VERSION,
    receipt_problem,
)
from aio_fleet.publisher_policy import APPS
from aio_fleet.qualified_transfer import digest
from aio_fleet.release_build import policy
from aio_fleet.release_chain import github
from aio_fleet.release_ledger import Ledger
from aio_fleet.release_owner import REPOSITORY
from aio_fleet.sealed_transfer import _unique
from aio_fleet.upstream import http_json


class ReviewError(Hold):
    """Messages here contain only local instructions or validated identifiers."""


def read_object(path):
    if path.is_symlink() or not path.is_file():
        raise ReviewError("Expected a regular JSON file")
    with path.open("rb") as stream:
        raw = stream.read(4 * 1024**2 + 1)
    if len(raw) > 4 * 1024**2:
        raise ReviewError("Review input exceeds 4 MiB")

    def invalid_constant(_):
        raise ReviewError("Invalid JSON number")

    doc = json.loads(raw, object_pairs_hook=_unique, parse_constant=invalid_constant)
    if not isinstance(doc, dict):
        raise ReviewError("Expected a JSON object")
    return raw, doc


def check(args):
    """An offline contract check. Never accept local evidence in a protected job."""
    if not (
        re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]*/[a-zA-Z0-9][a-zA-Z0-9_.-]*", args.repo)
        and VERSION.fullmatch(args.version)
        and SHA.fullmatch(args.source)
        and DIGEST.fullmatch(args.digest)
        and all(re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", item) for item in args.require)
    ):
        raise ReviewError(
            "Invalid repository, release version, source, index digest or check name"
        )
    raw, index = read_object(args.index)
    _, receipts = read_object(args.receipts)
    if digest(raw) != args.digest:
        raise ReviewError("Index bytes differ from the expected digest")
    cpus = set(args.platform)
    if (
        len(cpus) != len(args.platform)
        or set(receipts) != cpus
        or not all(isinstance(r, dict) for r in receipts.values())
    ):
        raise ReviewError("Require exactly one receipt for every expected platform")
    subjects = {cpu: r.get("digest") for cpu, r in receipts.items()}
    if (
        type(index.get("schemaVersion")) is not int
        or not isinstance(index.get("manifests"), list)
        or any(
            not isinstance(row, dict)
            or not isinstance(row.get("platform"), dict)
            or not isinstance(row.get("annotations", {}), dict)
            for row in index["manifests"]
        )
    ):
        raise ReviewError("Malformed index descriptors")
    try:
        verify(raw, args.digest, subjects)
    except (Hold, TypeError):
        raise ReviewError(
            "Index and receipt platforms or manifest digests differ"
        ) from None
    extra = set(args.require)
    if args.profile == "stateful":
        extra.update(STATEFUL)
    for cpu in sorted(cpus):
        row = receipts[cpu]
        problem = receipt_problem(
            row, args.repo, args.source, args.version, cpu, subjects[cpu], extra
        )
        missing = (
            sorted(k for k in COMMON | extra if row.get("tests", {}).get(k) != "passed")
            if isinstance(row.get("tests"), dict)
            else []
        )
        if missing:
            raise ReviewError(
                f"{cpu} missing or failing checks · " + ", ".join(missing)
            )
        if problem:
            raise ReviewError(f"{cpu} · {problem}")
        if any(value != "passed" for value in row["tests"].values()):
            raise ReviewError(f"{cpu} has an additional failed or skipped check")
    return "\n".join(
        [
            f"# Offline review · {args.repo} · {args.version}",
            "",
            "Index and receipt fields agree. Local data cannot prove test execution or authorize publication.",
            f"- Source `{args.source}`",
            f"- Index `{args.digest}`",
            *(f"- {cpu} `{subjects[cpu]}`" for cpu in sorted(cpus)),
            f"- Required checks per platform · {', '.join(sorted(COMMON | extra))}",
        ]
    )


def source_summary(result):
    """Show only controller-generated fields. Never paste upstream notes into Markdown."""
    plan = result["plan"]
    coverage = result["coverage"]
    local = result["local_controller"]
    aligned = not local["dirty"] and local["base"] == result["fleet"]
    lines = [
        f"# Source review · {plan['app']} · {plan['version']}",
        "",
        "Preview only. No reservation or publication.",
        "Clean current Fleet checkout."
        if aligned
        else "**Development preview. Repeat on clean Fleet main.**",
        "",
        f"- App base `{plan['base']}`",
        f"- Upstream `{result['upstream']}` · {result['paths_examined']} changed paths examined",
        f"- Fleet `{result['fleet']}` · policy `{result['policy']}`",
        f"- Ledger `{result['ledger']}` · preview pin `{result['review_pin']}`",
        f"- Upgrade from {', '.join(result['previous'])}",
        f"- Always check {', '.join(coverage['checks'])}",
        f"- Extended coverage for {', '.join(coverage['extended'])}",
    ]
    if "unknown" in coverage["review"]:
        lines.append("- Scope incomplete or ambiguous. Keep all extended checks.")
    lines += [
        "",
        "Review [source changes](source.patch) and [release metadata](release.patch) together.",
        "Recheck both signed changes and their merge checks before binding source.",
        "A new upstream pin or changed base requires a fresh preview.",
    ]
    return "\n".join(lines) + "\n"


def candidate_summary(target, run, report):
    """Only render fresh results returned by the collector, never caller-supplied files."""
    lines = [
        f"# Qualification review · {target.app}",
        "",
        "Review only. No publication approval or release admission.",
        "",
        f"- Build {run} · source `{target.source}`",
        f"- Candidate `{report['index']}`",
        f"- Fleet `{target.fleet}` · ledger `{target.ledger}`",
        f"- Reservation `{target.key}`",
        f"- [Evidence]({target.app}-{run}.json) `{digest(_canonical(report))}`",
    ]
    if report["kind"] == "native-review-only":
        lines.extend(
            f"- {cpu} `{pin}`" for cpu, pin in sorted(report["platforms"].items())
        )
        lines.append(
            "Native build verified. Field qualification and independent restore evidence remain separate."
        )
    elif report["kind"] == jobs.lab.REVIEW:
        facts = report["summary"]
        until = datetime.fromtimestamp(facts["review_until"], UTC).isoformat()
        lines += [
            f"- {report['plan']['version']} · {report['plan']['platform']}",
            f"- Direct upgrades from {', '.join(report['plan']['manifests'])}",
            f"- {facts['cases']} saved templates · {facts['launches']} launches · {facts['mutations']} negative mutations",
            f"- {facts['recoveries']} recoveries · {facts['retrievals']} retrievals",
            f"- {facts['requests']} requests · {facts['errors']} errors · {facts['records']} records",
            f"- Maximum monitoring gap {facts['max_gap']}s · review before {until}",
        ]
    else:
        raise ReviewError("Unknown collector report type")
    lines += [
        "",
        "Preserve original artifacts. Recheck the existing protected packet and required reviews before any transfer.",
    ]
    return "\n".join(lines) + "\n"


def last_checkpoint(read=http_json):
    """Schedule health only. A checkpoint start is never proof of CA delivery."""
    path = "/actions/workflows/stable-checkpoint.yml/runs?event=schedule&branch=main&per_page=10"
    runs = read(github(REPOSITORY) + path)["workflow_runs"]
    times = [
        datetime.fromisoformat(row["created_at"])
        for row in runs
        if row["event"] == "schedule"
        and row["head_branch"] == "main"
        and row["conclusion"] == "success"
    ]
    return max(times, default=None)


def status(ledger, doc, *, now, checkpoint):
    """Determine the safe next inspection without acquiring a writer or dispatching."""
    app = ledger.repo.name
    data = ledger.data
    if doc["channels"][app]["route"] != "sealed" or not data:
        raise Hold("Missing sealed channel state")
    active = data["active"]
    result = {
        "app": app,
        "floor": data["floor"],
        "ledger": ledger.head,
        "policy": transaction(doc),
        "stage": "idle",
        "next": "Preview the next eligible source.",
    }
    if data.get("writer") is not None:
        result.update(
            stage="hold",
            next="Writer present. Confirm the prior run ended and credentials expired or were revoked. Use protected recovery only.",
        )
    elif active is not None:
        records = active.get("records", {})
        if not isinstance(records, dict) or not all(
            isinstance(v, dict) and v for v in records.values()
        ):
            raise ReviewError(
                "Incomplete release records. Preserve state and inspect the ledger."
            )
        stage = release_sequence.record_stage(records) if records else "reserved"
        result.update(
            stage=stage, reservation=active["id"], version=active["claim"]["version"]
        )
        if stage in ("reserved", "source") and (
            active["image"] is not None or active["verified"]
        ):
            raise Hold("Image state contradicts the source checkpoint")
        if stage == "reserved":
            result["next"] = (
                "Reconcile source and release PRs, both merges and all four checks before binding."
            )
        elif stage == "source":
            result["next"] = (
                "Collect existing qualification runs before considering a build."
            )
        elif stage in ("build", "evidence"):
            result.update(
                stage="hold",
                next="Bound image. Preserve custody, reconcile both registries and review recovery. Never rebuild.",
            )
        elif stage == "distribution":
            release_readback.live(ledger, doc, active["id"])
            result["next"] = (
                "Reconcile the exact public smoke run before requesting another."
            )
        elif stage == "smoke":
            release_listing.verified_smoke(ledger, doc, active["id"])
            result["next"] = (
                "Check for an existing matching GitHub release before creation."
            )
        else:
            result["next"] = release_watch.observe(ledger, doc)
            try:
                last = checkpoint()
            except (OSError, RuntimeError, ValueError, KeyError, TypeError):
                # An unavailable scheduler must not mask independently verified delivery.
                last = None
            if (
                last is None
                or not last.tzinfo
                or not timedelta(0) <= now - last < timedelta(hours=2)
            ):
                result["warning"] = (
                    "No recent successful scheduled checkpoint. Recheck delivery directly."
                )
            else:
                result["last_checkpoint_start"] = last.isoformat()
    if ledger.head != ledger._remote():
        raise Hold("Ledger moved during observation")
    return result


def run(args):
    try:
        if args.task == "check":
            print(check(args))
            return 0
        if Path(args.manifest) != Path("fleet.yml"):
            raise ReviewError("Use the trusted Fleet manifest")
        if args.task == "collect":
            target = jobs.current(args.app, args.reservation)
            folder = jobs.private_folder(args.folder)
            build, report = jobs.step(target, folder)
            if report is None:
                print(
                    "Incomplete. Inspect missing or pending jobs. No dispatch requested."
                )
                return 2
            output = jobs.save_review(target, build, report, folder)
            summary = candidate_summary(target, build, report)
            jobs.save_report(output.with_suffix(".md"), summary.encode())
            print(summary)
            return 0
        repo = load_manifest(Path("fleet.yml")).repo(args.app)
        ledger = Ledger(repo)
        doc = policy()
        if args.task == "preview":
            if args.folder.resolve().is_relative_to(Path.cwd()):
                raise ReviewError("Keep previews outside Fleet")
            result, original, edits = preview.inspect(
                ledger, doc, args.version, args.upstream
            )
            preview.write(args.folder, result, original, edits)
            report = source_summary(result)
            jobs.save_report(args.folder / "review.md", report.encode())
            print(report)
            return 0
        state = status(ledger, doc, now=datetime.now(UTC), checkpoint=last_checkpoint)
        if args.json:
            print(json.dumps(state, sort_keys=True))
        else:
            print(f"{args.app} · {state['floor']} · {state['stage']}")
            print(state["next"])
            if state.get("warning"):
                print(state["warning"])
        return 1 if state["stage"] == "hold" else 0
    except (
        RuntimeError,
        OSError,
        OverflowError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
        AttributeError,
    ) as exc:
        # Public services can supply arbitrary text. Never print their raw responses.
        if args.task == "check":
            print(
                "Hold ·",
                str(exc)
                if isinstance(exc, ReviewError)
                else "Invalid, unreadable or duplicate JSON input.",
            )
            return 1
        # Do not expose upstream text or private tracebacks in reports.
        advice = {
            "preview": "Check release eligibility, exact source pins and the idle channel.",
            "collect": "Check the reservation, clean Fleet main, private folder and original workflow runs.",
            "status": "Inspect ledger continuity and the last verified public checkpoint.",
        }
        message = (
            str(exc)
            if isinstance(exc, ReviewError)
            or str(exc)
            in {
                "No eligible stable release in this window",
                "A writer or reservation already exists. Inspect it first.",
                "Ledger moved during observation",
                "Listing changed since interrupted closure",
                "Use clean, current Fleet main for a sealed channel",
                "Existing review report differs or is unsafe",
                "Require a private operator directory",
                "Keep qualification state outside the checkout",
                "Ambiguous qualification runs. Preserve the original artifacts.",
                "Qualification source, controller or ledger changed",
                "Served template or icon still differs",
                "No unique primary CA listing",
            }
            else advice[args.task]
        )
        if isinstance(exc, FileExistsError):
            message = "Use a new preview directory. Existing evidence was preserved."
        if getattr(args, "json", False):
            print(json.dumps({"stage": "hold", "next": message}))
        else:
            print(f"Hold · {args.task} · {message}")
        return 1


def register(sub):
    parser = sub.add_parser(
        "factory",
        help="Inspect a release without dispatching or publishing",
        allow_abbrev=False,
    )
    tasks = parser.add_subparsers(dest="task", required=True)
    local = tasks.add_parser(
        "check",
        help="Check a local index and receipt set for any package, offline",
        allow_abbrev=False,
    )
    local.add_argument("index", type=Path)
    local.add_argument("receipts", type=Path)
    for field in ("repo", "version", "source", "digest"):
        local.add_argument("--" + field, required=True)
    local.add_argument(
        "--platform",
        action="append",
        choices=["linux/amd64", "linux/arm64"],
        required=True,
    )
    local.add_argument(
        "--profile", choices=["stateful", "stateless"], default="stateful"
    )
    local.add_argument("--require", action="append", default=[], metavar="TEST")
    local.set_defaults(func=run)
    for name, help_text in (
        ("preview", "Compare source and release edits before reservation"),
        (
            "collect",
            "Inspect existing qualification jobs once and save verified results",
        ),
        ("status", "Read the current channel and recovery checkpoint"),
    ):
        task = tasks.add_parser(name, help=help_text, allow_abbrev=False)
        task.add_argument("app", choices=sorted(APPS))
        if name == "preview":
            task.add_argument("version")
            task.add_argument(
                "--upstream", type=Path, help="Trusted bare upstream Git repository"
            )
        if name == "collect":
            task.add_argument("reservation")
        if name != "status":
            task.add_argument(
                "folder",
                type=Path,
                help="Private review directory outside the checkout",
            )
        else:
            task.add_argument("--json", action="store_true")
        task.set_defaults(func=run)
