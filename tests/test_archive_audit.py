"""The outer digests are recomputed even for malformed archive fixtures."""

import hashlib
import io
import json
import tarfile
import zipfile

import pytest

from aio_fleet import archive_audit as audit
from aio_fleet.image_statements import BUILDKIT, PROVENANCE, SBOM
from aio_fleet.promotion import Hold
from aio_fleet.sealed_transfer import INDEX, MANIFEST


def sha(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def make_pair(tmp_path, fault, name="fastcrw-aio", arch="amd64", *, labels=None):
    files = {"oci-layout": b'{"imageLayoutVersion":"1.0.0"}'}

    def save(doc, **kw):
        data = json.dumps(doc).encode()
        key = sha(data)
        files["blobs/sha256/" + key[7:]] = data
        return {"digest": key, "size": len(data), **kw}

    source = "b" * 40 if fault == "source" else audit.FIXTURES[name][0]
    image = {"architecture": arch, "os": "linux"}
    config_type = "application/vnd.oci.image.config.v1+json"
    config = save(
        image if labels is None else {**image, "config": {"Labels": labels}},
        mediaType=config_type,
    )
    layer = save("data", mediaType="application/vnd.oci.image.layer.v1.tar")
    if fault == "tampered":
        files["blobs/sha256/" + layer["digest"][7:]] = b'"xxxx"'
    if fault == "external":
        layer["urls"] = ["https://example.invalid/object"]
    if fault == "size":
        layer["size"] += 1
    subject = save(
        {
            "schemaVersion": 2,
            "mediaType": MANIFEST,
            "config": config,
            "layers": [layer],
        },
        platform=image,
        mediaType=MANIFEST,
    )
    evidence = []
    for kind, predicate in [
        (SBOM, {"spdxVersion": "SPDX-2.3", "packages": [{}]}),
        (
            PROVENANCE,
            {
                "buildDefinition": {
                    "buildType": BUILDKIT,
                    "internalParameters": {
                        "github_run_id": "43" if fault == "run" else "42",
                        "github_repository": "wgross19/aio-fleet",
                    },
                },
                "runDetails": {
                    "metadata": {
                        "buildkit_metadata": {
                            "vcs": {
                                "revision": source,
                                "source": "https://github.com/wgross19/" + name,
                            }
                        }
                    }
                },
            },
        ),
    ]:
        evidence.append(
            save(
                {
                    "_type": "https://in-toto.io/Statement/v1",
                    "predicateType": kind,
                    "subject": [{"digest": {"sha256": subject["digest"][7:]}}],
                    "predicate": predicate,
                },
                mediaType="application/vnd.in-toto+json",
                annotations={"in-toto.io/predicate-type": kind},
            )
        )
    att = save(
        {
            "schemaVersion": 2,
            "mediaType": MANIFEST,
            "config": {
                "mediaType": config_type,
                "digest": sha(b"{}"),
                "size": 2,
                "data": "e10=" if fault == "inline" else "e30=",
            },
            "layers": evidence,
        },
        mediaType=MANIFEST,
        platform={"os": "unknown", "architecture": "unknown"},
        annotations={
            "vnd.docker.reference.digest": subject["digest"],
            "vnd.docker.reference.type": "attestation-manifest",
        },
    )
    index = save(
        {"schemaVersion": 2, "mediaType": INDEX, "manifests": [subject, att]},
        mediaType=INDEX,
    )
    files["index.json"] = json.dumps(
        {"schemaVersion": 2, "manifests": [index]}
    ).encode()
    if fault == "orphan":
        save("unreferenced")
    if fault == "path":
        files["../outside"] = b"extra"
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        rows = list(files.items())
        if fault == "duplicate":
            rows.append(rows[0])
        for key, value in rows:
            entry = tarfile.TarInfo(key)
            entry.size = len(value)
            if fault == "link" and key == "index.json":
                entry.type = tarfile.SYMTYPE
                entry.linkname = "../outside"
            tar.addfile(entry, io.BytesIO(value))
    data = raw.getvalue()
    report = {
        "index": index["digest"],
        "app": name,
        "config": config["digest"],
        "platform": "linux/" + arch,
        "subject": subject["digest"],
        "packages": 1,
        "sbom": evidence[0]["digest"],
        "provenance": evidence[1]["digest"],
        "revision": source,
        "fleet_run": "42",
        "archive_sha256": sha(data)[7:],
        "attempt": "2" if fault == "attempt" else "1",
        "fleet_revision": "f" * 40,
    }
    if fault == "receipt":
        report["config"] = sha(b"other")
    build = tmp_path / "build.zip"
    observed = tmp_path / "observation.zip"
    with zipfile.ZipFile(observed, "w") as out:
        out.writestr("candidate.json", json.dumps(report))
    with zipfile.ZipFile(build, "w") as out:
        out.writestr("image.tar", data)
        out.writestr("index", index["digest"] if fault != "index" else sha(b"other"))
        out.writestr("checksum", sha(data)[7:] if fault != "checksum" else "f" * 64)
        if fault == "extra":
            out.writestr("extra", "unexpected")
    return {
        "build": build,
        "observation": observed,
        "build_digest": sha(build.read_bytes()) if fault != "zip" else sha(b"other"),
        "report_digest": sha(observed.read_bytes())
        if fault != "report_zip"
        else sha(b"other"),
        "app": name,
        "arch": arch,
        "run": "42",
        "attempt": "1",
        "revision": "f" * 40,
    }


def test_valid(tmp_path):
    outcome = audit.verify_pair(**make_pair(tmp_path, None))
    assert outcome["objects"] == 7
    assert outcome["facts"]["packages"] == 1


@pytest.mark.parametrize(
    "fault",
    [
        "zip",
        "report_zip",
        "attempt",
        "run",
        "checksum",
        "tampered",
        "external",
        "size",
        "inline",
        "orphan",
        "path",
        "duplicate",
        "link",
        "index",
        "extra",
        "receipt",
    ],
)
def test_refuse_inconsistent_archive(tmp_path, fault):
    pair = make_pair(tmp_path, fault)
    with pytest.raises(Hold):
        audit.verify_pair(**pair)
