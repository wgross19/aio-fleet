"""Coalesce scheduled polls only. A deferred target is never a passing check."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


def _read(resource):
    # Use only Actions read access with the workflow token. Never pass the installation token to this subprocess.
    output = subprocess.check_output(
        ["gh", "api", f"repos/{os.environ['GITHUB_REPOSITORY']}/{resource}"],
        env={k: os.environ[k] for k in ("PATH", "HOME", "GH_TOKEN")},
        timeout=10,
    )
    return json.loads(output)


def _job(target):
    if (
        target.get("publish") is not True
        or target.get("source") != "main"
        or target.get("event") != "push"
    ):
        return None
    components = ",".join(target["publish_components"]) or "all"
    return f"poll-registry-publish ({target['repo']} / {components} / {target['sha']})"


def pages(read, path, key):
    for page in range(1, 11):
        result = read(f"{path}&page={page}")
        yield from result[key]
        if len(result[key]) < 100 or result.get("total_count") == page * 100:
            break


def coalesce(targets, fleet_sha, current, read=_read):
    wanted = {name for t in targets if (name := _job(t))}
    if not wanted:
        return targets
    found = {}
    for status in ("waiting", "pending"):
        runs = pages(
            read, f"actions/runs?status={status}&per_page=100", "workflow_runs"
        )
        for run in runs:
            if (
                run["id"] == current
                or run["head_sha"] != fleet_sha
                or run["path"] != ".github/workflows/control-plane.yml"
                or run["head_branch"] != "main"
                or run["event"] != "schedule"
                or run["status"] != status
            ):
                continue
            jobs = pages(
                read, f"actions/runs/{int(run['id'])}/jobs?per_page=100", "jobs"
            )
            for job in jobs:
                if (
                    job["status"] in {"waiting", "pending"}
                    and job["conclusion"] is None
                    and job["name"] in wanted
                ):
                    found.setdefault(job["name"], run["id"])
            if wanted == found.keys():
                break
        if wanted == found.keys():
            break
    if found:
        print(
            f"Deferred {len(found)} duplicate protected publisher(s). No checks marked passed.",
            file=sys.stderr,
        )
    return [t for t in targets if _job(t) not in found]


def main():
    if os.environ.get("GITHUB_EVENT_NAME") != "schedule":
        return
    path = Path("poll-targets.json")
    payload = json.loads(path.read_text())
    try:
        kept = coalesce(
            payload["targets"],
            os.environ["GITHUB_SHA"],
            int(os.environ["GITHUB_RUN_ID"]),
        )
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        # A failed lookup never counts as validation or suppresses a target.
        print(
            "::warning::Publish queue unavailable, retaining normal poll targets",
            file=sys.stderr,
        )
        return
    if kept != payload["targets"]:
        payload["targets"] = kept
        path.write_text(json.dumps(payload) + "\n")


if __name__ == "__main__":
    main()
