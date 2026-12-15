"""Trusted read-only discovery for the public stable release window."""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import asdict
from datetime import date, datetime, timezone
from pathlib import Path

from aio_fleet.customer_notes import changes
from aio_fleet.daily_release import EASTERN, release_history, select_daily
from aio_fleet.manifest import RepoConfig, load_manifest
from aio_fleet.upstream import SEMVER_RE, http_json, is_prerelease_version

SHA = re.compile(r"[0-9a-f]{40}")


def prior_releases(repo: RepoConfig) -> list[str]:
    """Use published AIO tags for the upgrade matrix. Do not infer shipment from main."""
    versions = []
    for entry in release_history(repo.github_repo):
        if entry.get("draft") is not False or entry.get("prerelease") is not False:
            continue
        tag = entry["tag_name"]
        version, _, revision = tag.rpartition("-aio.")
        if not (SEMVER_RE.fullmatch(version) and re.fullmatch("[1-9][0-9]*", revision)):
            continue
        if is_prerelease_version(version):
            continue
        published = datetime.fromisoformat(entry["published_at"])
        if published.tzinfo is None:
            raise ValueError("AIO release publication time lacks timezone")
        versions.append((published, tag))
    return [t for _, t in sorted(set(versions), reverse=True)[:2]]


def discover(repo: RepoConfig, now: datetime, last_closed: date | None = None) -> dict:
    if (
        repo.raw.get("public") is not True
        or repo.raw.get("catalog_published") is not True
    ):
        raise ValueError("unregistered public application")
    sources = [
        c["repo"]
        for c in repo.raw["upstream_monitor"]
        if c.get("version_key")
        == repo.raw.get("upstream_version_key", "UPSTREAM_VERSION")
        and c.get("strategy") == "pr"
        and c.get("stable_only") is True
    ]
    if len(sources) != 1:
        raise ValueError("missing unique primary upstream")
    upstream = sources[0]
    prior = prior_releases(repo)
    if not prior:
        raise ValueError("no prior stable AIO release")
    current = prior[0].rpartition("-aio.")[0]
    releases = release_history(upstream)
    if not releases:
        raise ValueError("no release history, tag-only event time is required")
    choice = select_daily(
        app=repo.name,
        now=now,
        releases=releases,
        current=current,
        last_closed=last_closed,
    )
    report = {
        "app": repo.name,
        "upstream": upstream,
        "previous": prior,
        "candidate": None,
    }
    if choice is None:
        return report
    # Query the exact tag. Do not use an ambiguous branch or a default branch commit.
    base = f"https://api.github.com/repos/{upstream}/git"
    obj = http_json(f"{base}/ref/tags/{choice.tag}")["object"]
    for _ in range(5):
        if not SHA.fullmatch(obj["sha"]):
            raise ValueError("malformed upstream SHA")
        if obj["type"] == "commit":
            break
        if obj["type"] != "tag":
            raise ValueError("release tag is not a commit")
        obj = http_json(f"{base}/tags/{obj['sha']}")["object"]
    else:
        raise ValueError("excessive tag indirection")
    report["candidate"] = {
        **asdict(choice),
        "published_at": choice.published_at.isoformat(),
        "upstream_sha": obj["sha"],
        "history": changes(
            releases, current, choice.tag, now.astimezone(EASTERN).date()
        ),
        "included_tags": list(choice.included_tags),
    }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=Path("fleet.yml"))
    parser.add_argument("--last-closed", type=date.fromisoformat)
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    report = {
        "mode": "shadow",
        "local_date": str(now.astimezone(EASTERN).date()),
        "apps": [],
    }
    failed = False
    for repo in load_manifest(args.manifest).repos.values():
        if (
            repo.raw.get("public") is not True
            or repo.raw.get("catalog_published") is not True
        ):
            continue
        try:
            report["apps"].append(discover(repo, now, args.last_closed))
        except (ValueError, TypeError, KeyError, AttributeError, OSError) as exc:
            # A public artifact never contains arbitrary server responses.
            report["apps"].append({"app": repo.name, "error": type(exc).__name__})
            failed = True
    print(json.dumps(report, indent=2))
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
