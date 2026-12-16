import hashlib
import json
from fnmatch import fnmatchcase
from pathlib import Path

import pytest
import yaml

from aio_fleet import base_transfer as b


def test_readme_alone_does_not_request_base_publication():
    workflow = yaml.safe_load(
        (Path(__file__).parents[1] / ".github/workflows/aio-base.yml").read_text()
    )
    events = workflow[True]
    paths = events["push"]["paths"]
    assert paths == ["infra/aio-base/**", "!infra/aio-base/README.md"]
    assert events["push"]["branches"] == ["main"]
    assert "workflow_dispatch" in events
    # A README-only PR still exercises the build and local transfer rehearsal.
    assert "infra/aio-base/**" in events["pull_request"]["paths"]
    assert "!infra/aio-base/README.md" not in events["pull_request"]["paths"]

    def triggers(*changes):
        include, exclude = paths
        return any(
            fnmatchcase(path, include) and not fnmatchcase(path, exclude[1:])
            for path in changes
        )

    doc = "infra/aio-base/README.md"
    assert not triggers(doc)
    assert not triggers(doc, "docs/distribution.md", ".github/workflows/aio-base.yml")
    for source in ("Dockerfile", "aio-harden", "nested/new-source"):
        path = "infra/aio-base/" + source
        assert triggers(path)
        assert triggers(doc, path)


def test_writer_isolated():
    workflow = yaml.safe_load(
        (Path(__file__).parents[1] / ".github/workflows/aio-base.yml").read_text()
    )
    assert workflow["permissions"] == {"contents": "read"}
    for key in ("build", "rehearse"):
        job = workflow["jobs"][key]
        assert "secrets." not in str(job)
        assert "environment" not in job and "permissions" not in job
    writer = workflow["jobs"]["publish-aio-base"]
    assert writer["needs"] == ["build", "rehearse"]
    assert writer["environment"] == "registry-publish"
    assert "refs/heads/main" in writer["if"] and "pull_request" not in writer["if"]
    assert "build-push-action" not in str(writer)
    assert (
        writer["steps"][0]["with"]["sparse-checkout"]
        == "src/aio_fleet/base_transfer.py"
    )
    assert "--preflight" in writer["steps"][2]["run"]
    assert "--publish" in writer["steps"][-1]["run"]
    assert b.PUBLIC == ("docker.io/dub19/aio-base", "ghcr.io/wgross19/aio-base")


def test_stale_or_pr_head(monkeypatch):
    monkeypatch.setenv("GITHUB_SHA", "a" * 40)
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv(
        "GITHUB_WORKFLOW_REF",
        b.REPO + "/.github/workflows/aio-base.yml@refs/heads/main",
    )
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    with pytest.raises(RuntimeError, match="Only reviewed"):
        b.check_main()
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.setattr(
        b.subprocess, "check_output", lambda *a, **k: "b" * 40 + "\trefs/heads/main"
    )
    with pytest.raises(RuntimeError, match="advanced"):
        b.check_main()


@pytest.mark.parametrize(
    "fault", ["checksum", "digest", "platform", "subject", "duplicate", None]
)
def test_transfer_identity(monkeypatch, tmp_path, fault):
    path = tmp_path / "archive"
    path.write_bytes(b"fixture")
    checksum = hashlib.sha256(b"fixture").hexdigest()
    items = []
    for i, arch in enumerate(["amd64", "arm64"]):
        digest = "sha256:" + str(i) * 64
        items.append(
            {"platform": {"architecture": arch, "os": "linux"}, "digest": digest}
        )
        items.append(
            {
                "platform": {"os": "unknown", "architecture": "unknown"},
                "digest": "sha256:" + str(i + 2) * 64,
                "annotations": {
                    "vnd.docker.reference.type": "attestation-manifest",
                    "vnd.docker.reference.digest": digest,
                },
            }
        )
    if fault == "platform":
        items[0]["platform"]["architecture"] = "other"
    if fault == "subject":
        items[1]["annotations"]["vnd.docker.reference.digest"] = "sha256:" + "9" * 64
    if fault == "duplicate":
        items.append(items[0])
    raw = json.dumps({"schemaVersion": 2, "manifests": items}).encode()
    monkeypatch.setattr(b, "inspect", lambda ref: raw)
    expected = "sha256:" + hashlib.sha256(raw).hexdigest()
    if fault:
        with pytest.raises(RuntimeError):
            b.verify_archive(
                path,
                "changed" if fault == "checksum" else checksum,
                "changed" if fault == "digest" else expected,
            )
    else:
        assert b.verify_archive(path, checksum, expected) == raw


@pytest.mark.parametrize(
    "fault",
    [
        "conflict",
        "stale",
        "lost",
        "corrupt",
        "missing",
        "unseen",
        "foreign",
        "partial",
        "late",
        "race",
        "old",
        None,
    ],
)
def test_copy_order_and_restart(monkeypatch, tmp_path, fault):
    tag = "s6-3.2.1.1"
    targets = ["docker://" + n + ":" + v for v in (tag, "latest") for n in b.PUBLIC]
    old = ["docker://" + n + ":" + b.BASELINE for n in b.PUBLIC]
    data = dict.fromkeys(old + targets[2:], b"old")
    monkeypatch.setattr(b, "PREVIOUS", "sha256:" + hashlib.sha256(b"old").hexdigest())
    copies = []
    if fault == "conflict":
        data[targets[1]] = b"other"
    if fault == "missing":
        del data[targets[3]]
    if fault == "unseen":
        del data[old[1]]
    if fault == "old":
        data[old[0]] = b"older"
    if fault == "foreign":
        data[targets[2]] = b"unknown"
    if fault == "partial":
        data[targets[3]] = b"new"

    def check():
        if fault == "stale":
            raise RuntimeError("advanced")
        if fault == "late" and len(copies) == 2:
            data[targets[3]] = b"other"
        if fault == "race":
            data[targets[0]] = b"other"

    def run(cmd, **kwargs):
        assert "--preserve-digests" in cmd and "--all" in cmd
        assert not any("tls-verify=false" in x for x in cmd)
        copies.append(cmd[-1])
        data[cmd[-1]] = b"bad" if fault == "corrupt" else b"new"
        if fault == "lost" and len(copies) == 3:
            raise TimeoutError

    monkeypatch.setattr(b.subprocess, "run", run)
    monkeypatch.setattr(b, "inspect", lambda ref, local: data.get(ref))
    monkeypatch.setattr(b, "check_main", check)

    def publish():
        b.transfer(tmp_path, b"new", tag, publish=True)

    if fault not in ("lost", None):
        with pytest.raises(RuntimeError):
            publish()
        assert copies == (
            targets[:1]
            if fault == "corrupt"
            else targets[:2]
            if fault == "late"
            else []
        )
        return
    b.transfer(tmp_path, b"new", tag, publish=True, preflight=True)
    assert not copies
    if fault == "lost":
        with pytest.raises(TimeoutError):
            publish()
    publish()
    publish()
    assert copies == targets
