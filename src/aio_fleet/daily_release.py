"""Read-only release planner. Call once per stable channel with a complete release listing.

The caller must resolve and freeze the source SHA before claiming the returned slot.
Only a transactional claim in shared storage can authorize creating new work.
"""

import argparse
import json
import re
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from aio_fleet.manifest import load_manifest
from aio_fleet.upstream import (
    SEMVER_RE,
    http_json,
    is_prerelease_version,
    version_sort_key,
)

EASTERN = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class DailySelection:
    slot: str
    tag: str
    published_at: datetime
    included_tags: tuple[str, ...]


def select_daily(
    *,
    app: str,
    now: datetime,
    releases: list[dict],
    current: str,
    last_closed: date | None = None,
    claimed: bool = False,
) -> DailySelection | None:
    """Use publication day. A watermark allows a missed run to catch up once."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("timezone-aware clock required")
    local = now.astimezone(EASTERN)
    today = local.date()
    if local.time() < time(0, 37):
        return None
    if last_closed is not None and last_closed >= today:
        raise ValueError("watermark must refer to a closed calendar day")
    if not SEMVER_RE.fullmatch(current) or is_prerelease_version(current):
        raise ValueError("expected a stable upstream version as the floor")
    start = (
        last_closed + timedelta(days=1) if last_closed else today - timedelta(days=1)
    )
    if claimed or start >= today:
        return None
    floor = version_sort_key(current)
    candidates = {}
    for item in releases:
        if not isinstance(item, dict):
            raise ValueError("invalid release entry")
        if item.get("draft") is True or item.get("prerelease") is True:
            continue
        if item.get("draft") is not False or item.get("prerelease") is not False:
            raise ValueError("unknown GitHub release status")
        tag = item.get("tag_name")
        if not isinstance(tag, str) or not tag:
            raise ValueError("missing tag name")
        if not SEMVER_RE.fullmatch(tag) or is_prerelease_version(tag):
            continue
        published = item.get("published_at")
        if not isinstance(published, str):
            raise ValueError("missing publication timestamp")
        instant = datetime.fromisoformat(published)
        if instant.tzinfo is None:
            raise ValueError("publication time must have a timezone")
        if not start <= instant.astimezone(EASTERN).date() < today:
            continue
        version = version_sort_key(tag)
        if version > floor:
            record = (instant, tag)
            if candidates.setdefault(version, record) != record:
                raise ValueError(f"conflicting release records for {tag}")
    if not candidates:
        return None
    ordered = [candidates[k] for k in sorted(candidates)]
    instant, tag = ordered[-1]
    return DailySelection(
        f"{app}/stable/{today.isoformat()}", tag, instant, tuple(t for _, t in ordered)
    )


def release_history(upstream: str) -> list[dict]:
    """Read all pages. GitHub page order is not a publication watermark."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", upstream):
        raise ValueError("invalid upstream repository")
    items = []
    for page in range(1, 101):
        batch = http_json(
            f"https://api.github.com/repos/{upstream}/releases?per_page=100&page={page}"
        )
        if not isinstance(batch, list):
            raise ValueError("unexpected GitHub Releases response")
        items.extend(batch)
        if len(batch) < 100:
            return items
    raise ValueError("release history truncated, refusing partial selection")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", required=True)
    parser.add_argument(
        "--current",
        required=True,
        help="Upstream version in the last verified public image",
    )
    parser.add_argument("--manifest", type=Path, default=Path("fleet.yml"))
    parser.add_argument("--now", type=datetime.fromisoformat)
    parser.add_argument("--last-closed", type=date.fromisoformat)
    parser.add_argument(
        "--snapshot",
        type=Path,
        help="Complete GitHub Releases JSON for an offline replay",
    )
    args = parser.parse_args()
    repo = load_manifest(args.manifest).repo(args.app)
    if (
        repo.raw.get("public") is not True
        or repo.raw.get("catalog_published") is not True
    ):
        parser.error("app is outside the public catalog")
    sources = [
        m["repo"]
        for m in repo.raw["upstream_monitor"]
        if m.get("version_key")
        == repo.raw.get("upstream_version_key", "UPSTREAM_VERSION")
        and m.get("strategy") == "pr"
        and m.get("stable_only") is True
    ]
    if len(sources) != 1:
        parser.error("expected one stable primary upstream")
    now = args.now or datetime.now(timezone.utc)
    history = (
        json.loads(args.snapshot.read_text())
        if args.snapshot
        else release_history(sources[0])
    )
    if not isinstance(history, list):
        parser.error("expected a GitHub Releases array")
    result = select_daily(
        app=repo.name,
        now=now,
        releases=history,
        current=args.current,
        last_closed=args.last_closed,
    )
    print(
        json.dumps(
            {
                "mode": "preview",
                "upstream": sources[0],
                "candidate": asdict(result) if result else None,
            },
            default=str,
        )
    )


if __name__ == "__main__":
    main()
