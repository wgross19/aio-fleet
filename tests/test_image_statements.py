"""Synthetic OCI and in-toto objects, including valid hashes over false claims."""

import hashlib
import json
from types import SimpleNamespace

import pytest

from aio_fleet import image_statements as evidence
from aio_fleet.promotion import Hold

APP = "fastcrw-aio"
REV = "a" * 40
IMAGE = "sha256:" + "b" * 64


def scenario(fault=None):
    objects = {}

    def save(kind, doc):
        raw = json.dumps(doc).encode()
        key = "sha256:" + hashlib.sha256(raw).hexdigest()
        objects[kind, key] = raw
        return {"digest": key, "size": len(raw)}

    layers = []
    for kind, predicate in [
        (
            evidence.SBOM,
            {
                "spdxVersion": "SPDX-2.3",
                "packages": [] if fault == "empty" else [{"name": "fixture"}],
            },
        ),
        (
            evidence.PROVENANCE,
            {
                "buildDefinition": {
                    "buildType": evidence.BUILDKIT,
                    "internalParameters": {
                        "github_repository": "wrong"
                        if fault == "builder"
                        else "wgross19/aio-fleet",
                        "github_run_id": "42",
                    },
                },
                "runDetails": {
                    "metadata": {
                        "buildkit_metadata": {
                            "vcs": {
                                "revision": "d" * 40 if fault == "revision" else REV,
                                "source": "https://github.com/wgross19/"
                                + ("other" if fault == "repo" else APP),
                            }
                        }
                    }
                },
            },
        ),
    ]:
        statement = {
            "_type": "https://in-toto.io/Statement/v1",
            "predicateType": kind,
            "predicate": predicate,
            "subject": [
                {"digest": {"sha256": "e" * 64 if fault == "subject" else IMAGE[7:]}}
            ],
        }
        layer = save("blobs", statement)
        layer.update(
            mediaType="application/vnd.in-toto+json",
            annotations={
                "in-toto.io/predicate-type": "wrong" if fault == "annotation" else kind
            },
        )
        layers.append(layer)
    if fault == "duplicate":
        layers.append(layers[0])
    if fault == "missing":
        layers.pop()
    if fault == "size":
        layers[0]["size"] += 1
    if fault == "bytes":
        objects["blobs", layers[0]["digest"]] = b"!" * layers[0]["size"]
    att = save("manifests", {"schemaVersion": 2, "layers": layers})
    att.update(
        platform={"architecture": "unknown", "os": "unknown"},
        annotations={
            "vnd.docker.reference.digest": "sha256:" + "f" * 64
            if fault == "orphan"
            else IMAGE,
            "vnd.docker.reference.type": "attestation-manifest",
        },
    )
    images = [{"digest": IMAGE, "platform": {"architecture": "amd64", "os": "linux"}}]
    if fault != "absent":
        images.append(att)
    if fault == "repeated":
        images.append(att)
    index = save("manifests", {"schemaVersion": 2, "manifests": images})
    return index["digest"], lambda kind, key: objects[kind, key]


def test_bound_statements():
    digest, read = scenario()
    record = evidence.statement_set(APP, REV, digest, {"linux/amd64": IMAGE}, read)[
        "linux/amd64"
    ]
    assert record["subject"] == IMAGE and record["revision"] == REV
    assert record["fleet_run"] == "42" and record["packages"] == 1
    assert record["sbom"] != record["provenance"]


@pytest.mark.parametrize(
    "fault",
    [
        "empty",
        "builder",
        "repo",
        "revision",
        "subject",
        "annotation",
        "duplicate",
        "missing",
        "size",
        "bytes",
        "orphan",
        "absent",
        "repeated",
    ],
)
def test_wrong_evidence_holds(fault):
    digest, read = scenario(fault)
    with pytest.raises(Hold):
        evidence.statement_set(APP, REV, digest, {"linux/amd64": IMAGE}, read)


def test_no_arbitrary_registry():
    with pytest.raises(Hold):
        evidence.public_reader(APP, "other.invalid/example")


@pytest.mark.parametrize("fault", [None, "tag", "registry", "manual"])
def test_cross_checks(monkeypatch, fault):
    digest, read = scenario()
    repo = SimpleNamespace(name=APP, github_repo="wgross19/" + APP)
    manual = "sha-" + REV
    version = "v1.2.3-aio.1"
    tags = {manual: digest, version: digest}
    platforms = {"linux/amd64": IMAGE}
    report = {
        "manifests": {"hub": tags, "ghcr": tags},
        "platforms": {version: platforms},
    }
    legacy = {
        "source_tag": manual,
        "platforms": platforms,
        "publish_run": 41 if fault == "manual" else 42,
    }
    monkeypatch.setattr(
        evidence,
        "http_json",
        lambda url: {
            "sha": "f" * 40 if fault == "tag" else REV,
            "target_commitish": REV,
            "tag_name": version,
        },
    )
    monkeypatch.setattr(
        evidence,
        "public_reader",
        lambda app, image: (
            scenario("bytes")[1] if image == "ghcr" and fault == "registry" else read
        ),
    )
    if fault:
        with pytest.raises(Hold):
            evidence.audit(repo, report, legacy)
    else:
        assert set(evidence.audit(repo, report, legacy)) == set(tags)
