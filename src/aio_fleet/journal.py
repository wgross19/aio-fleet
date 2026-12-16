"""Rehearse the daily release plan using an append-only Git commit history.

This journal is isolated from publication. It grants no authority to build, merge
or publish. Never execute anything from the state branch or an app checkout.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
from contextvars import ContextVar
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from aio_fleet.customer_notes import markdown
from aio_fleet.daily_release import EASTERN
from aio_fleet.manifest import load_manifest
from aio_fleet.nightly import SHA, discover
from aio_fleet.upstream import resolve_github_tarball_sha

BRANCH = "refs/heads/factory-shadow-state"
# Only the guarded production publisher supplies a narrowly scoped git environment.
GIT_SESSION = ContextVar("GIT_SESSION", default=None)
FILE = "journal.json"


def initial():
    return {"schema": 1, "mode": "shadow", "apps": {}}


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def transaction(plan):
    return hashlib.sha256(canonical(plan).encode()).hexdigest()


def git(*args, data=None, allowed=(0,)):
    proc = subprocess.run(
        ["git", *args],
        check=False,
        text=True,
        input=data,
        capture_output=True,
        timeout=90,
        env=GIT_SESSION.get() or {**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )
    if proc.returncode not in allowed:
        raise RuntimeError(
            f"State operation {args[0]} failed. Re-read remote state before retrying."
        )
    return proc.stdout.strip()


def read():
    head = git("ls-remote", "--exit-code", "--refs", "origin", BRANCH, allowed=(0, 2))
    if not head:
        return None, initial()
    git("fetch", "--no-tags", "--depth=1", "origin", BRANCH)
    sha = git("rev-parse", "FETCH_HEAD")
    if not SHA.fullmatch(sha) or git("ls-tree", "--name-only", sha) != FILE:
        raise ValueError("Unexpected journal branch")
    state = json.loads(git("show", f"{sha}:{FILE}"))
    if (
        state["schema"] != 1
        or state["mode"] != "shadow"
        or not isinstance(state["apps"], dict)
    ):
        raise ValueError("Unexpected journal format")
    return sha, state


def write(parent, state):
    blob = git("hash-object", "-w", "--stdin", data=canonical(state) + "\n")
    tree = git("mktree", data=f"100644 blob {blob}\t{FILE}\n")
    ancestry = ["-p", parent] if parent else []
    commit = git(
        "-c",
        "user.name=github-actions[bot]",
        "-c",
        "user.email=41898282+github-actions[bot]@users.noreply.github.com",
        "commit-tree",
        tree,
        *ancestry,
        "-m",
        "chore: checkpoint daily shadow observations",
    )
    # Normal (never forced) push of a single-parent commit. A concurrent writer
    # makes this a non-fast-forward. No build can depend on uncommitted output.
    git("push", "origin", f"{commit}:{BRANCH}")
    if git("ls-remote", "--refs", "origin", BRANCH).split()[0] != commit:
        raise RuntimeError("Journal head moved, retry from remote")
    return commit


def validate_entry(name, entry):
    """Validate the previous window even when catching up after a missed day."""
    try:
        plan = entry["plan"]
        closed = date.fromisoformat(entry["closed"])
        end = (closed + timedelta(days=1)).isoformat()
        candidate = plan["candidate"]
        if (
            closed.isoformat() != entry["closed"]
            or transaction(plan) != entry["id"]
            or plan["app"] != name
            or plan["window_end"] != end
            or date.fromisoformat(plan["window_start"]) > closed
            or (candidate is not None and candidate["slot"] != f"{name}/stable/{end}")
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Frozen observation failed validation") from exc
    return closed


def verify_record(parent, expected):
    """Never report a successful checkpoint until its contents are read back."""
    actual_parent, actual = read()
    if actual_parent != parent or canonical(actual) != canonical(expected):
        raise RuntimeError("Checkpoint changed during readback")
    for name, entry in actual["apps"].items():
        validate_entry(name, entry)
    return {
        "event": os.environ["GITHUB_EVENT_NAME"],
        "run": os.environ.get("GITHUB_RUN_ID"),
        "attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
        "checkpoint": parent,
        "transactions": {
            name: {"id": entry["id"], "closed": entry["closed"]}
            for name, entry in actual["apps"].items()
        },
    }


def advance(repo, entry, now):
    today = now.astimezone(EASTERN).date()
    yesterday = today - timedelta(days=1)
    day = today.isoformat()
    previous = validate_entry(repo.name, entry) if entry is not None else None
    if previous and previous > yesterday:
        raise ValueError("Journal time is ahead of the clock")
    if previous == yesterday:
        return entry
    local = now.astimezone(EASTERN)
    if local.hour == 0 and local.minute < 37:
        return None
    plan = discover(repo, now, previous)
    choice = plan["candidate"]
    if choice:
        if choice["slot"] != f"{repo.name}/stable/{day}":
            raise ValueError("Unexpected slot")
        if repo.name == "fastcrw-aio":
            digest = resolve_github_tarball_sha(plan["upstream"], choice["tag"])
            choice["tarball_sha256"] = digest
        # Freeze the chosen tag once. Check for a withdrawn or moved source after
        # retrieving archive bytes. No other tag may be substituted.
        check = discover(repo, now, previous)
        if (
            not check["candidate"]
            or any(
                choice[k] != check["candidate"][k]
                for k in ("tag", "upstream_sha", "included_tags", "history")
            )
            or check["previous"] != plan["previous"]
        ):
            raise ValueError("Release changed during reservation")
    plan["window_start"] = (
        (previous + timedelta(days=1)) if previous else yesterday
    ).isoformat()
    plan["window_end"] = day
    result = {"closed": yesterday.isoformat(), "plan": plan, "id": transaction(plan)}
    validate_entry(repo.name, result)
    return result


def collect(manifest, state, now):
    if now.tzinfo is None:
        raise ValueError("Timezone-aware clock required")
    failures = {}
    for repo in manifest.repos.values():
        if (
            repo.raw.get("public") is not True
            or repo.raw.get("catalog_published") is not True
        ):
            continue
        try:
            entry = advance(repo, state["apps"].get(repo.name), now)
            if entry:
                state["apps"][repo.name] = entry
        except (KeyError, ValueError, TypeError, OSError, AttributeError) as exc:
            failures[repo.name] = type(exc).__name__
    return failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record", action="store_true")
    args = parser.parse_args()
    if args.record and not (
        os.getenv("GITHUB_REPOSITORY") == "wgross19/aio-fleet"
        and os.getenv("GITHUB_REF") == "refs/heads/main"
        and os.getenv("GITHUB_EVENT_NAME") in {"schedule", "workflow_dispatch"}
        and os.getenv("GITHUB_WORKFLOW_REF")
        == "wgross19/aio-fleet/.github/workflows/stable-checkpoint.yml@refs/heads/main"
    ):
        raise SystemExit(
            "Only the default branch checkpoint workflow can store shadow state"
        )
    parent, state = read() if args.record else (None, initial())
    for name, entry in state["apps"].items():
        validate_entry(name, entry)
    original = canonical(state)
    errors = collect(load_manifest(Path("fleet.yml")), state, datetime.now(UTC))
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as output:
            for name, entry in state["apps"].items():
                if name in errors or not entry["plan"]["candidate"]:
                    continue
                try:
                    draft = markdown(entry["plan"])
                except (ValueError, KeyError):
                    draft = f"## {name} held pending complete upstream notes"
                print(draft, file=output)
    if args.record and canonical(state) != original:
        parent = write(parent, state)
    if args.record and not errors and parent:
        print("Verified shadow checkpoint", canonical(verify_record(parent, state)))
    print(json.dumps({"checkpoint": parent, "errors": errors, **state}, indent=2))
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
