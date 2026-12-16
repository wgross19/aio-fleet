"""Check historical BuildKit statements. No signature or publication authority."""

import hashlib
import json
import re
from urllib.request import Request, urlopen

from aio_fleet.promotion import Hold, verify
from aio_fleet.public_release import APP_TESTS, DIGEST, SHA
from aio_fleet.upstream import http_json

SBOM = "https://spdx.dev/Document"
PROVENANCE = "https://slsa.dev/provenance/v1"
BUILDKIT = (
    "https://github.com/moby/buildkit/blob/master/docs/attestations/slsa-definitions.md"
)
LIMIT = 32 * 1024 * 1024
BASE_REVISION = "f58aa3a3a82f1a5b17ee88ed3d6b6ffafa894f70"
BASE_INDEX = "sha256:203e643ac3360e7c0930aa007fcaa0780d69cb068b5ce1bfe55bf1dfa4f36126"
BASE_RUN = "32688981673"


def public_reader(app, image):
    """Anonymous pulls only. Do not forward registry authorization on redirects."""
    if app not in APP_TESTS:
        raise Hold("Unexpected public image")
    if image == "docker.io/dub19/" + app:
        host, auth = (
            "registry-1.docker.io",
            "https://auth.docker.io/token?service=registry.docker.io",
        )
    elif image == "ghcr.io/wgross19/" + app:
        host, auth = "ghcr.io", "https://ghcr.io/token?service=ghcr.io"
    else:
        raise Hold("Unexpected image destination")
    path = image.split("/", 1)[1]
    with urlopen(auth + "&scope=repository:" + path + ":pull", timeout=30) as response:
        token = json.loads(response.read(65536))["token"]

    def read(kind, digest):
        if kind not in ("manifests", "blobs") or not DIGEST.fullmatch(digest):
            raise Hold("Invalid registry object")
        request = Request(f"https://{host}/v2/{path}/{kind}/{digest}")
        request.add_unredirected_header("Authorization", "Bearer " + token)
        if kind == "manifests":
            request.add_header(
                "Accept",
                "application/vnd.oci.image.index.v1+json,application/vnd.oci.image.manifest.v1+json",
            )
        with urlopen(request, timeout=45) as response:
            data = response.read(LIMIT + 1)
        if len(data) > LIMIT:
            raise Hold("Oversized evidence")
        return data

    return read


def statement_set(app, revision, index_digest, platforms, read):
    """Match content to independently supplied image and source pins."""
    history = (app, revision, index_digest) == ("aio-fleet", BASE_REVISION, BASE_INDEX)
    if (
        (app not in APP_TESTS and not history)
        or not SHA.fullmatch(revision)
        or not DIGEST.fullmatch(index_digest)
    ):
        raise Hold("Invalid source identity")
    raw = read("manifests", index_digest)
    verify(raw, index_digest, platforms)
    subjects = {d: p for p, d in platforms.items()}
    if len(subjects) != len(platforms):
        raise Hold("Duplicate platform digest")

    def child(kind, descriptor):
        digest = descriptor["digest"]
        if not DIGEST.fullmatch(digest) or not 0 < descriptor["size"] <= LIMIT:
            raise Hold("Invalid descriptor")
        data = read(kind, digest)
        if (
            len(data) != descriptor["size"]
            or "sha256:" + hashlib.sha256(data).hexdigest() != digest
        ):
            raise Hold("Evidence byte mismatch")
        return json.loads(data)

    results = {}
    for item in json.loads(raw)["manifests"]:
        if item["platform"]["os"] != "unknown":
            continue
        annotations = item["annotations"]
        digest = annotations["vnd.docker.reference.digest"]
        if digest not in subjects or subjects[digest] in results:
            raise Hold("Unmatched or duplicate evidence")
        manifest = child("manifests", item)
        if manifest["schemaVersion"] != 2:
            raise Hold("Unexpected attestation schema")
        layers = {}
        for layer in manifest["layers"]:
            kind = layer["annotations"]["in-toto.io/predicate-type"]
            if (
                kind not in (SBOM, PROVENANCE)
                or kind in layers
                or layer["mediaType"] != "application/vnd.in-toto+json"
            ):
                raise Hold("Unknown or duplicate statement")
            doc = child("blobs", layer)
            if (
                doc["_type"] != "https://in-toto.io/Statement/v1"
                or doc["predicateType"] != kind
                or not doc["subject"]
                or any(sub["digest"]["sha256"] != digest[7:] for sub in doc["subject"])
            ):
                raise Hold("Wrong statement subject or type")
            layers[kind] = (layer["digest"], doc["predicate"])
        if set(layers) != {SBOM, PROVENANCE}:
            raise Hold("Incomplete statement pair")
        sbom_id, spdx = layers[SBOM]
        provenance_id, provenance = layers[PROVENANCE]
        if (
            spdx["spdxVersion"] != "SPDX-2.3"
            or not isinstance(spdx["packages"], list)
            or not spdx["packages"]
        ):
            raise Hold("Missing SPDX package inventory")
        definition = provenance["buildDefinition"]
        builder = definition["internalParameters"]
        vcs = provenance["runDetails"]["metadata"]["buildkit_metadata"]["vcs"]
        run = str(builder["github_run_id"])
        if (
            definition["buildType"] != BUILDKIT
            or builder["github_repository"] != "wgross19/aio-fleet"
            or not re.fullmatch("[1-9][0-9]*", run)
            or vcs["source"].removesuffix(".git")
            not in (
                "https://github.com/wgross19/" + app,
                "git@github.com:wgross19/" + app,
            )
            or vcs["revision"] != revision
            or history
            and (
                run != BASE_RUN
                or builder.get("github_workflow_ref")
                != "wgross19/aio-fleet/.github/workflows/aio-base.yml@refs/heads/main"
                or vcs.get("localdir:context") != "infra/aio-base"
                or vcs.get("localdir:dockerfile") != "infra/aio-base"
            )
        ):
            raise Hold("Build source mismatch")
        results[subjects[digest]] = {
            "subject": digest,
            "sbom": sbom_id,
            "packages": len(spdx["packages"]),
            "provenance": provenance_id,
            "revision": revision,
            "fleet_run": run,
        }
    if set(results) != set(platforms):
        raise Hold("Missing platform evidence")
    return results


def audit(repo, report, legacy):
    pins = report["platforms"].copy()
    revisions = {}
    for tag in pins:
        url = "https://api.github.com/repos/" + repo.github_repo
        release = http_json(url + "/releases/tags/" + tag)
        revision = http_json(url + "/commits/" + tag)["sha"]
        if release["tag_name"] != tag or release["target_commitish"] != revision:
            raise Hold("Release and tag source differ")
        revisions[tag] = revision
    if legacy:
        tag = legacy["source_tag"]
        pins[tag] = legacy["platforms"]
        revisions[tag] = tag[4:]
    receipts = []
    for image, records in report["manifests"].items():
        read = public_reader(repo.name, image)
        rows = {}
        for tag, platforms in pins.items():
            rows[tag] = statement_set(
                repo.name, revisions[tag], records[tag], platforms, read
            )
            if (
                legacy
                and tag == legacy["source_tag"]
                and any(
                    r["fleet_run"] != str(legacy["publish_run"])
                    for r in rows[tag].values()
                )
            ):
                raise Hold("Unexpected manual publisher")
        receipts.append(rows)
    if len(receipts) != 2 or receipts[0] != receipts[1]:
        raise Hold("Inconsistent registry evidence")
    return receipts[0]
