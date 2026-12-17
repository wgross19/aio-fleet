"""Read public manifests without executing images or advancing the release ledger."""

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path

from aio_fleet.image_statements import audit
from aio_fleet.manifest import DUAL, load_manifest
from aio_fleet.nightly import prior_releases
from aio_fleet.promotion import Hold, Skopeo, verify
from aio_fleet.public_release import APP_TESTS, DIGEST, VERSION


# Preserve complete old indexes during and after the move to AMD64. A new
# single-platform version must never silently replace either of these histories.
DUAL_HISTORY = {
    "gbrain-aio": {
        "v0.60.764.0-aio.1",
        "v0.60.607.0-aio.1",
        "sha-17b447a07dae69a60b79d58376404eccccb03086",
    },
    "honcho-aio": {"v3.3.0-aio.2", "v3.3.0-aio.1"},
}


def history_platforms(repo, tag):
    if tag in DUAL_HISTORY.get(repo.name, ()):
        return DUAL.split(",")
    return repo.publish_platforms.split(",")


def expected(repo, versions, rows):
    if (
        repo.name not in APP_TESTS
        or repo.raw.get("public") is not True
        or repo.raw.get("catalog_published") is not True
    ):
        raise Hold("outside public catalog")
    if (
        len(set(versions)) != 2
        or len(versions) != 2
        or not all(VERSION.fullmatch(v) for v in versions)
    ):
        raise Hold("expected two published versions")
    pins = {v: {} for v in versions}
    for row in rows:
        if row["app"] != repo.name:
            continue
        version = row["version"]
        platform = "linux/" + row["arch"]
        digest = row["dockerhub"]
        if (
            version not in pins
            or platform in pins[version]
            or not DIGEST.fullmatch(digest)
            or digest != row["ghcr"]
            or row["matched"] is not True
        ):
            raise Hold("invalid historical observation")
        pins[version][platform] = digest
    if any(sorted(row) != history_platforms(repo, tag) for tag, row in pins.items()):
        raise Hold("incomplete historical platform coverage")
    return pins


def inspect_channel(repo, versions, rows, read, legacy=None):
    """Strict by default. A historical inventory never authorizes cutover."""
    pins = expected(repo, versions, rows)
    tags = [*versions, "latest"]
    latest = pins[versions[0]]
    if legacy is not None:
        if (
            legacy["newest_release"] != versions[0]
            or not re.fullmatch(r"sha-[0-9a-f]{40}", legacy["source_tag"])
            or not DIGEST.fullmatch(legacy["index"])
            or set(legacy["platforms"]) != set(latest)
            or not all(DIGEST.fullmatch(v) for v in legacy["platforms"].values())
        ):
            raise Hold("Invalid legacy channel record")
        latest = legacy["platforms"]
        tags.append(legacy["source_tag"])
    records = {}
    errors = []
    for image in ("docker.io/" + repo.image_name, "ghcr.io/" + repo.github_repo):
        records[image] = {}
        for tag in tags:
            try:
                raw = read(image + ":" + tag)
                if not raw:
                    raise Hold("missing public tag")
                digest = "sha256:" + hashlib.sha256(raw).hexdigest()
                print(image, tag, digest, flush=True)
                targets = pins.get(tag, latest)
                if legacy is not None and tag not in pins and digest != legacy["index"]:
                    raise Hold("legacy index changed")
                # Single-platform registries can serve a manifest directly.
                if len(targets) != 1 or digest not in targets.values():
                    verify(raw, digest, targets)
                records[image][tag] = digest
            except (
                Hold,
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
                OSError,
                subprocess.SubprocessError,
            ) as exc:
                reason = str(exc) if isinstance(exc, Hold) else type(exc).__name__
                errors.append(f"{image}:{tag} {reason}")
    if errors:
        raise Hold(" | ".join(errors))
    first, second = records.values()
    if first != second or (legacy is None and first["latest"] != first[versions[0]]):
        raise Hold("index divergence or latest differs from newest public release")
    return {
        "manifests": records,
        "platforms": pins,
        "latest_platforms": latest,
        "additional_upgrade_required": legacy is not None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--inventory",
        action="store_true",
        help="Include the separately pinned November manual publishes. No cutover.",
    )
    parser.add_argument(
        "--statements",
        action="store_true",
        help="Check SPDX and provenance against exact public platform and source digests.",
    )
    args = parser.parse_args()
    legacy = (
        json.loads(Path("docs/legacy-channels.json").read_text())
        if args.inventory
        else {}
    )
    rows = json.loads(Path("catalog/docs/image-observations.json").read_text())
    repos = load_manifest(Path("fleet.yml")).repos
    failed = False
    for app in sorted(APP_TESTS):
        try:
            repo = repos[app]
            if (
                repo.raw.get("public") is not True
                or repo.raw.get("catalog_published") is not True
            ):
                raise Hold("outside public catalog")
            report = inspect_channel(
                repo, prior_releases(repo), rows, Skopeo().read, legacy.get(app)
            )
            if args.statements:
                report["observed_statements"] = audit(repo, report, legacy.get(app))
            if report["additional_upgrade_required"]:
                print(
                    f"::warning::{app} production held. Additional upgrade required from {legacy[app]['source_tag']}."
                )
            print(app, json.dumps(report, sort_keys=True), flush=True)
        except (
            Hold,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            OSError,
            subprocess.SubprocessError,
        ) as exc:
            print(
                app,
                "unverified",
                str(exc) if isinstance(exc, Hold) else type(exc).__name__,
                flush=True,
            )
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
