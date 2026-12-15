"""Read public manifests without executing images or advancing the release ledger."""

import hashlib
import json
from pathlib import Path

from aio_fleet.manifest import load_manifest
from aio_fleet.nightly import prior_releases
from aio_fleet.promotion import Hold, Skopeo, verify
from aio_fleet.public_release import APP_TESTS, DIGEST, VERSION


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
    platforms = set(repo.get("publish_platforms").split(","))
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
    if any(set(values) != platforms for values in pins.values()):
        raise Hold("incomplete historical platform coverage")
    return pins


def inspect_channel(repo, versions, rows, read):
    pins = expected(repo, versions, rows)
    records = {}
    for image in ("docker.io/" + repo.image_name, "ghcr.io/" + repo.github_repo):
        records[image] = {}
        for tag in [*versions, "latest"]:
            raw = read(image + ":" + tag)
            if not raw:
                raise Hold("missing public tag")
            digest = "sha256:" + hashlib.sha256(raw).hexdigest()
            print(image, tag, digest, flush=True)
            targets = pins[versions[0] if tag == "latest" else tag]
            # Single-platform registries can serve a manifest directly.
            if len(targets) != 1 or digest not in targets.values():
                verify(raw, digest, targets)
            records[image][tag] = digest
    first, second = records.values()
    if first != second or first["latest"] != first[versions[0]]:
        raise Hold("index divergence or latest differs from newest public release")
    return {"manifests": records, "platforms": pins}


def main():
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
            report = inspect_channel(repo, prior_releases(repo), rows, Skopeo().read)
            print(app, json.dumps(report, sort_keys=True), flush=True)
        except Exception as exc:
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
