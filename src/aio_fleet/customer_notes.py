"""Cumulative public notes between the last shipped upstream and the proposed pin."""

import hashlib
import re
from datetime import datetime

from aio_fleet.daily_release import EASTERN
from aio_fleet.safety import RISK_KEYWORDS
from aio_fleet.upstream import SEMVER_RE, is_prerelease_version, version_sort_key

IMPACT = {
    "auth": "Verify existing credentials and API clients.",
    "config": "Keep your saved template and compare configuration options.",
    "docker": "Check container settings and persistent storage.",
    "env": "Review changed environment variables.",
    "mail": "Verify email settings.",
    "migration": "Test data migration and restore before upgrading.",
    "otel": "Review telemetry configuration.",
    "port": "Verify port mappings and client URLs.",
    "postgres": "Verify your PostgreSQL backup.",
    "redis": "Check Redis persistence and recovery.",
    "volume": "Confirm every data directory maps to durable storage.",
    "breaking": "Review the linked breaking changes before updating.",
}


def changes(entries, current, selected, today):
    """Include earlier unshipped changes even when the build window is one day."""
    floor = version_sort_key(current)
    ceiling = version_sort_key(selected)
    result = {}
    for item in entries:
        if item.get("draft") is not False or item.get("prerelease") is not False:
            continue
        tag = item["tag_name"]
        if not SEMVER_RE.fullmatch(tag) or is_prerelease_version(tag):
            continue
        key = version_sort_key(tag)
        if not floor < key <= ceiling:
            continue
        when = datetime.fromisoformat(item["published_at"])
        if when.tzinfo is None:
            raise ValueError("Missing time zone")
        if when.astimezone(EASTERN).date() >= today:
            continue
        body = item.get("body")
        usable = (
            isinstance(body, str)
            and body.strip()
            and not re.match(
                r"<!doctype\s+html\b|<(?:html|head|body)(?:\s|>|/)",
                body.lstrip("\ufeff \t\r\n"),
                re.I,
            )
        )
        # Never interpolate arbitrary upstream Markdown, links or mentions into
        # release text. Preserve provenance and expose a fixed vocabulary only.
        info = {
            "tag": tag,
            "notes_sha256": hashlib.sha256(body.encode()).hexdigest()
            if usable
            else None,
            "signals": sorted(
                k
                for k in RISK_KEYWORDS
                if usable
                and re.search(
                    rf"(?<![a-z]){k}(?:s|uration|entication|ql)?(?![a-z])", body, re.I
                )
            ),
        }
        if result.setdefault(key, info) != info:
            raise ValueError("Conflicting upstream notes")
    if ceiling not in result or result[ceiling]["tag"] != selected:
        raise ValueError("Missing final release")
    return [result[key] for key in sorted(result)]


def markdown(plan):
    choice = plan["candidate"]
    history = choice["history"]
    if not history or any(not item["notes_sha256"] for item in history):
        raise ValueError("Missing cumulative release notes")
    first = plan["previous"][0]
    repo = plan["upstream"]
    lines = [
        f"## {plan['app']} upgrade from {first}",
        "",
        f"Updates the bundled application to {choice['tag']}. This includes {len(history)} upstream releases.",
        "",
        "### Before updating",
        "",
    ]
    if plan["app"] == "fastcrw-aio":
        lines += [
            (
                "- **Pause automatic updates.** Before replacing the container, follow the "
                "[FastCRW upgrade guide](https://github.com/wgross19/fastcrw-aio/blob/main/docs/upgrading.md). "
                "Save your Unraid template, stop the container and back up /config and /data. "
                "Restore any anonymous volumes to new host folders and verify the files and both path mappings."
            ),
            (
                "- Saved custom engine lists can prevent startup. Keep your current image, "
                "ports and credentials. Test your settings on a copy before switching."
            ),
        ]
    else:
        lines += [
            "- Save your Unraid template and verify a backup of each persistent directory.",
            "- Keep your current paths, ports and credentials. Check the service after updating.",
        ]
    lines += [
        "- If recovery is needed, restore the matching data and image together. An older image cannot reverse a database migration.",
        "",
        "### Upstream changes",
        "",
    ]
    for item in history:
        tag = item["tag"]
        impact = " ".join(IMPACT[k] for k in item["signals"])
        lines.append(
            f"- [{tag}](https://github.com/{repo}/releases/tag/{tag})"
            + (" " + impact if impact else "")
        )
    lines += [
        "",
        f"[Selected source](https://github.com/{repo}/commit/{choice['upstream_sha']})",
    ]
    return "\n".join(lines) + "\n"
