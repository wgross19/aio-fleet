"""Resume first-attempt qualification from the bound source and Actions history.

The only permitted requests are a native build and the two read-only lab scopes.
Titles locate work. They never prove that the jobs ran or identify accepted bytes.
"""

import argparse
import os
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from aio_fleet import dind_lab as lab
from aio_fleet import hosted_receipts as hosted
from aio_fleet import release_api
from aio_fleet import release_build as native
from aio_fleet.evidence_store import EvidenceStore, _canonical
from aio_fleet.field_evidence import inspect_run
from aio_fleet.manifest import load_manifest
from aio_fleet.promotion import Hold
from aio_fleet.publisher_policy import APPS
from aio_fleet.release_chain import tip
from aio_fleet.release_ledger import Ledger
from aio_fleet.release_owner import REPOSITORY
from aio_fleet.upstream import github_token


@dataclass(frozen=True)
class Target:
    app: str
    key: str
    fleet: str
    ledger: str
    source: str

    def job(self, scope, build=None):
        if self.app not in APPS or not re.fullmatch("[0-9a-f]{64}", self.key):
            raise Hold("Invalid qualification target")
        if scope == "build" and build is None:
            return (
                native.WORKFLOW,
                f"Qualify {self.app} / {self.key}",
                {"app": self.app, "reservation": self.key},
            )
        if self.app != lab.APP or scope not in lab.GROUPS:
            raise Hold("Only GBrain uses the Docker Manager lab")
        hosted.positive(build)
        return (
            lab.WORKFLOW,
            f"DinD {scope} / {build} / {self.key}",
            {"reservation": self.key, "build_run": str(build), "scope": scope},
        )


def current(app, key):
    repo = load_manifest(Path("fleet.yml")).repo(app)
    ledger = Ledger(repo)
    state = native.stable(repo, key, ledger)
    fleet = tip(REPOSITORY)
    if (
        native.policy()["channels"][app]["route"] != "sealed"
        or subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        != fleet
        or subprocess.check_output(["git", "status", "--porcelain"])
    ):
        raise Hold("Use clean, current Fleet main for a sealed channel")
    if app == lab.APP:
        lab.profile_plan(state["version"], lab.bound_history(ledger.data))
    return Target(app, key, fleet, ledger.head, state["main_sha"])


def guard(target):
    if current(target.app, target.key) != target:
        raise Hold("Qualification source, controller or ledger changed")


def history(workflow):
    # Include older controllers. A changed Fleet revision must not trigger a rebuild.
    path = f"/repos/{REPOSITORY}/actions/workflows/{Path(workflow).name}/runs"
    rows = []
    total = None
    seen = set()
    for page in range(1, 11):
        result = release_api.request(
            github_token(),
            "GET",
            path + f"?event=workflow_dispatch&branch=main&per_page=100&page={page}",
        )
        if total is None:
            total = result["total_count"]
        batch = result["workflow_runs"]
        ids = {hosted.positive(r["id"]) for r in batch}
        if (
            result["total_count"] != total
            or total >= 1000
            or seen & ids
            or len(ids) != len(batch)
            or len(batch) != min(100, total - len(rows))
        ):
            raise Hold(
                "Incomplete or changing Actions history. Reconcile before dispatch."
            )
        seen.update(ids)
        rows.extend(batch)
        if len(rows) == total:
            return rows
    raise Hold("Incomplete Actions history")


def locate(rows, target, scope, build=None, retry=()):
    workflow, title, _ = target.job(scope, build)
    matches = [x for x in rows if x["display_title"] == title]
    if not matches:
        return "missing", None
    for item in matches:
        if (
            item["path"] != workflow
            or item["event"] != "workflow_dispatch"
            or item["head_sha"] != target.fleet
            or item["head_branch"] != "main"
            or item["run_attempt"] != 1
            or hosted.positive(item["id"]) <= (build or 0)
            or any(
                item[k]["id"] != hosted.FLEET_ID
                for k in ("repository", "head_repository")
            )
            or any(item[k]["id"] != hosted.OWNER for k in ("actor", "triggering_actor"))
        ):
            raise Hold("Untrusted qualification run")
    last = max(matches, key=lambda x: x["id"])
    if any(
        r is not last
        and (
            r["status"] != "completed"
            or r["conclusion"] not in ("failure", "cancelled", "timed_out")
        )
        for r in matches
    ):
        raise Hold("Ambiguous qualification runs. Preserve the original artifacts.")
    run = last["id"]
    if last["status"] != "completed":
        if last["status"] not in (
            "queued",
            "in_progress",
            "requested",
            "waiting",
            "pending",
        ):
            raise Hold("Unknown Actions state")
        return "waiting", run
    if last["conclusion"] == "success":
        return "complete", run
    if run in retry and last["conclusion"] in ("failure", "cancelled", "timed_out"):
        return "retry", run
    raise Hold(
        f"{scope} run {run} failed. Inspect the failed step before any fresh dispatch."
    )


def dispatch(target, scope, build):
    workflow, _, inputs = target.job(scope, build)
    guard(target)
    # No controller, ledger writer, arbitrary ref, caller-supplied path or CLI command.
    release_api.request(
        github_token(),
        "POST",
        f"/repos/{REPOSITORY}/actions/workflows/{Path(workflow).name}/dispatches",
        {"ref": "main", "inputs": inputs},
    )


def step(target, folder, *, execute=False, retry=(), verified=None):
    """A lost POST response cannot trigger another send using this working folder."""
    guard(target)

    def one(rows, scope, build=None):
        status, run = locate(rows, target, scope, build, retry)
        if (
            scope == "build"
            and verified is not None
            and (status, run) != ("complete", verified)
        ):
            raise Hold("Previously verified build changed")
        print(scope, status, run or "-", flush=True)
        if status == "complete":
            return run
        if status in ("missing", "retry") and execute:
            marker = (
                folder
                / f"{target.fleet}-{target.key}-{scope}-{build or 0}-{run or 0}.sent"
            )
            try:
                with marker.open("x") as stream:
                    stream.write(
                        "Reconcile Actions before retrying an uncertain request.\n"
                    )
            except FileExistsError:
                print("Waiting for Actions to confirm a previous request.", flush=True)
            else:
                dispatch(target, scope, build)
        return None

    build = one(history(native.WORKFLOW), "build")
    if not build:
        return None, None
    if build != verified or target.app != lab.APP:
        repo = load_manifest(Path("fleet.yml")).repo(target.app)
        ledger = Ledger(repo)
        if ledger.head != target.ledger:
            raise Hold("Source moved")
        source = ledger.data["active"]["records"]["source"]
        with tempfile.TemporaryDirectory() as tmp:
            result, _ = inspect_run(
                EvidenceStore(Path(tmp) / "evidence"),
                repo,
                source,
                target.key,
                build,
                target.fleet,
            )
        if result["source"] != target.source or result["reservation"] != target.key:
            raise Hold("Candidate substitution")
        guard(target)
        if target.app != lab.APP:
            return build, {
                "kind": "native-review-only",
                "build": result["build_run"],
                "controller": target.fleet,
                "source": target.source,
                "reservation": target.key,
                "index": result["index"],
                "platforms": result["platforms"],
                "evidence": lab.dm.pin(result),
            }
    rows = history(lab.WORKFLOW)
    # Resolve any failed or ambiguous sibling before starting another paid job.
    for scope in lab.GROUPS:
        locate(rows, target, scope, build, retry)
    runs = {scope: one(rows, scope, build) for scope in lab.GROUPS}
    if not all(runs.values()):
        return build, None
    return build, lab.review(
        target.key,
        build,
        runs,
        archives=folder / f"labs-{build}-{runs['matrix']}-{runs['checks']}",
    )


def save_report(output, raw):
    # A crash may leave an unused temporary file, never a partial final report.
    with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as stream:
        staged = Path(stream.name)
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        try:
            os.link(staged, output)
        except FileExistsError:
            if (
                output.is_symlink()
                or not output.is_file()
                or output.read_bytes() != raw
            ):
                raise Hold("Existing review report differs or is unsafe") from None
    finally:
        staged.unlink()


def private_folder(path):
    folder = path.resolve()
    if folder.is_relative_to(Path.cwd()):
        raise Hold("Keep qualification state outside the checkout")
    folder.mkdir(mode=0o700, exist_ok=True)
    if (
        not folder.is_dir()
        or folder.stat().st_uid != os.getuid()
        or folder.stat().st_mode & 0o077
    ):
        raise Hold("Require a private operator directory")
    return folder


def save_review(target, verified, report, folder):
    guard(target)
    output = folder / f"{target.app}-{verified}.json"
    raw = _canonical(report)
    save_report(output, raw)
    print("Review only", output, lab.digest(raw))
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", choices=sorted(APPS))
    parser.add_argument("reservation")
    parser.add_argument(
        "folder",
        type=Path,
        help="Private working directory outside the checkout. Reuse on resume.",
    )
    parser.add_argument(
        "--dispatch",
        metavar="AUTHORIZED_FLEET_SHA",
        help="Allow only the missing qualification jobs on this exact Fleet revision",
    )
    parser.add_argument(
        "--retry-failed", type=int, action="append", default=[], metavar="RUN"
    )
    args = parser.parse_args()
    target = current(args.app, args.reservation)
    if args.dispatch is not None and args.dispatch != target.fleet:
        raise Hold("Different approved Fleet revision")
    if args.retry_failed:
        if not args.dispatch:
            raise Hold("A retry needs explicit qualification scope")
        for run in args.retry_failed:
            hosted.positive(run)
    os.umask(0o077)
    folder = private_folder(args.folder)
    end = time.monotonic() + 3 * 3600
    verified = None
    while True:
        verified, report = step(
            target,
            folder,
            execute=bool(args.dispatch),
            retry=args.retry_failed,
            verified=verified,
        )
        if report is not None:
            save_review(target, verified, report, folder)
            return
        if not args.dispatch:
            return
        if time.monotonic() >= end:
            raise Hold(
                "Time limit. Reconcile Actions and resume with the same directory."
            )
        time.sleep(45)


if __name__ == "__main__":
    main()
