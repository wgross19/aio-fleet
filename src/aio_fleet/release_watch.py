"""Read-only delivery observation. No credentials for a writer, no dispatch."""

import os
import sys
from pathlib import Path

from aio_fleet import release_catalog as catalog
from aio_fleet import release_listing as listing
from aio_fleet.journal import transaction
from aio_fleet.manifest import load_manifest
from aio_fleet.promotion import Hold
from aio_fleet.publisher_policy import APPS
from aio_fleet.release_build import policy
from aio_fleet.release_dispatch import request
from aio_fleet.release_feed import PendingScan
from aio_fleet.release_ledger import Ledger
from aio_fleet.upstream import http_json


def merged_number(key, read=http_json):
    # Discovery only. The normal finish preflight checks the original PR,
    # bot, signed head, merge ancestry, assets and both validator jobs.
    rows = read(
        catalog.ROOT + "/pulls?state=closed&base=main&sort=updated&per_page=100"
    )
    matches = [
        row["number"]
        for row in rows
        if row["merged_at"]
        and row["head"]["ref"]
        == catalog.api.branch(catalog.branch_key(key, row["base"]["sha"]), "catalog")
    ]
    if not matches and len(rows) < 100:
        return None
    if len(matches) != 1:
        raise Hold("Expected one merged catalog proposal in recent history")
    return matches[0]


def observe(ledger, doc, read=http_json):
    app = ledger.repo.name
    data = ledger.data
    if not data or doc["channels"][app]["route"] != "sealed":
        raise Hold("Missing sealed ledger")
    if data.get("writer"):
        return "Writer present. Check status before resuming."
    active = data["active"]
    if active is None:
        return "No active release."
    records = active.get("records", {})
    if "github_release" not in records:
        return "Awaiting publication and GitHub release."
    key = active["id"]

    def stable():
        if ledger.head != ledger._remote():
            raise Hold("Ledger moved during observation")

    number = merged_number(key, read)
    if number is None:
        stable()
        if "listing" in records:
            raise Hold("Listing changed since interrupted closure")
        return "Awaiting matching catalog merge."
    req = request(
        {
            "APP": app,
            "OPERATION": "finish",
            "RESERVATION": key,
            "CATALOG_PR": str(number),
            "SOURCE_PR": "",
            "RELEASE_PR": "",
            "SMOKE_RUN": "",
            "RECOVERY_HEAD": "",
        }
    )
    try:
        proof = listing.prepare(ledger, doc, req)
    except PendingScan:
        stable()
        if "listing" in records:
            raise Hold("Listing changed since interrupted closure") from None
        return "Registry and release verified. Awaiting a post-merge primary scan."
    recorded = records.get("listing")
    if "listing" in records and (
        not recorded
        or listing.pin("finish", recorded) != listing.pin("finish", proof)
        or recorded["feed"]["updated"] > proof["feed"]["updated"]
    ):
        raise Hold("Listing changed since interrupted closure")
    stable()
    return (
        f"Delivery verified. Review finish for reservation `{key}`, catalog PR #{req.catalog}, "
        f"head `{ledger.head}`, pin `{listing.pin('finish', proof)}`. Still open."
    )


def main():
    if sys.argv[1:] == ["--pending"]:
        # Scheduling hint only. No GitHub token, no authorization or state writes.
        manifest = load_manifest(Path("fleet.yml"))
        for app in APPS:
            data = Ledger(manifest.repo(app)).data or {}
            if "github_release" in (data.get("active") or {}).get("records", {}):
                with Path(os.environ["GITHUB_OUTPUT"]).open("a") as out:
                    print("pending=true", file=out)
                return
        return
    doc = policy()
    if transaction(doc) != os.environ["FLEET_ACTIVE_POLICY"]:
        raise Hold("Inactive policy")
    manifest = load_manifest(Path("fleet.yml"))
    held = []
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as out:
        print("## Delivery observation (read only)", file=out)
        for app in APPS:
            if doc["channels"][app]["route"] != "sealed":
                continue
            try:
                result = observe(Ledger(manifest.repo(app)), doc)
            except (RuntimeError, ValueError, OSError, KeyError, TypeError) as exc:
                # Never copy remote input or private evidence into Markdown.
                detail = str(exc).split(":")[0]
                known = {
                    "Served template or icon still differs",
                    "No unique primary CA listing",
                    "Primary feed field differs",
                    "Primary feed settings differ",
                    "Primary feed categories differ",
                    "Primary feed is pending a fresh scan after this catalog merge",
                    "Ledger moved during observation",
                    "Expected one merged catalog proposal in recent history",
                    "Listing changed since interrupted closure",
                    "Public release or previous shipment differs from the approved pair",
                }
                reason = detail if detail in known else type(exc).__name__
                result = f"Hold ({reason}). Inspect catalog and finish preflight."
                held.append(app)
            print(f"- **{app}** {result}", file=out)
    if held:
        raise Hold("Delivery unresolved for " + ", ".join(held))


if __name__ == "__main__":
    main()
