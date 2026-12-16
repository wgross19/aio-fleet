import hashlib
import json
import sys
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


def test_both_registry_checks_precede_approval_and_credential_access():
    workflow = yaml.safe_load(
        (Path(__file__).parents[1] / ".github/workflows/aio-base.yml").read_text()
    )
    jobs = workflow["jobs"]
    assert set(jobs) == {"build", "rehearse", "publish-aio-base"}
    review = jobs["rehearse"]
    writer = jobs["publish-aio-base"]
    assert review["needs"] == "build"
    assert set(review) == {"needs", "runs-on", "timeout-minutes", "steps", "outputs"}
    assert review["outputs"] == {"approval_ready": "${{ steps.preflight.outcome }}"}
    condition = (
        "github.repository == 'wgross19/aio-fleet' && github.ref == 'refs/heads/main' "
        "&& (github.event_name == 'push' || github.event_name == 'workflow_dispatch')"
    )
    assert (
        writer["if"]
        == condition + " && needs.rehearse.outputs.approval_ready == 'success'"
    )
    assert writer["needs"] == ["build", "rehearse"]
    assert writer.get("continue-on-error") is None
    assert set(review["steps"][-1]) == {"name", "if", "id", "run", "env"}
    assert review["steps"][-1]["id"] == "preflight"
    assert review["steps"][-1]["if"] == condition
    assert "login-action" not in str(review)
    assert "--publish" not in str(review) and "github.token" not in str(review)
    assert review["steps"][0]["with"] == writer["steps"][0]["with"]
    assert review["steps"][0]["with"]["persist-credentials"] is False
    assert review["steps"][1] == writer["steps"][1]
    assert (
        review["steps"][-2]["run"].count("python3 -I src/aio_fleet/base_transfer.py\n")
        == 2
    )
    for step in (review["steps"][-1], writer["steps"][2]):
        assert step["env"] == {
            "ARCHIVE_SHA": "${{ needs.build.outputs.archive }}",
            "INDEX_DIGEST": "${{ needs.build.outputs.digest }}",
        }
        assert step["run"].strip().splitlines() == [
            "set -euo pipefail",
            "python3 -I src/aio_fleet/base_transfer.py --preflight",
        ]
    assert "login-action" not in str(writer["steps"][:3])
    assert "secrets." not in str(writer["steps"][:3])
    identity, hub, ghcr, transfer = writer["steps"][3:]
    assert identity["env"] == {
        "PUBLISHER_ID": "${{ secrets.FLEET_DOCKERHUB_USERNAME }}"
    }
    assert identity["run"].strip().splitlines() == [
        "set -euo pipefail",
        'test "$PUBLISHER_ID" = dub19',
    ]
    assert all("docker/login-action@" in step["uses"] for step in (hub, ghcr))
    assert hub["with"] == {
        "username": "${{ secrets.FLEET_DOCKERHUB_USERNAME }}",
        "password": "${{ secrets.FLEET_DOCKERHUB_TOKEN }}",
    }
    assert ghcr["with"] == {
        "registry": "ghcr.io",
        "username": "${{ github.actor }}",
        "password": "${{ github.token }}",
    }
    assert str(workflow).count("secrets.FLEET_DOCKERHUB_TOKEN") == 1
    assert "secrets.DOCKERHUB_" not in str(workflow)
    assert "--publish" in transfer["run"]


@pytest.mark.parametrize(
    "fault",
    ["stale", "checksum", "missing", "denied", "conflict", "latest", "partial", None],
)
def test_public_preflight_reads_only(monkeypatch, tmp_path, fault):
    old = b"previous"
    new = b"candidate"
    tag = "s6-3.2.1.1"
    version, mirror = b.PUBLIC
    current = {
        f"docker://{name}:{key}": old
        for name in b.PUBLIC
        for key in (b.BASELINE, "latest")
    }
    if fault == "missing":
        del current[f"docker://{mirror}:{b.BASELINE}"]
    if fault == "conflict":
        current[f"docker://{mirror}:{tag}"] = b"different"
    if fault in {"partial", "latest"}:
        current[f"docker://{version}:latest"] = new if fault == "partial" else b"moved"

    def check():
        events.append("main")
        if fault == "stale":
            raise RuntimeError("stale")

    def archive(path, checksum, index):
        assert events == ["main"]
        assert (path, checksum, index) == (
            tmp_path / "overlay.tar",
            "checksum",
            "index",
        )
        events.append("archive")
        if fault == "checksum":
            raise RuntimeError("changed archive")
        return new

    def inspect(ref, local):
        assert local is False and events[:2] == ["main", "archive"]
        events.append(ref)
        if fault == "denied" and ref.startswith("docker://ghcr.io/"):
            raise RuntimeError("unavailable")
        return current.get(ref)

    def unexpected(*args, **kwargs):
        pytest.fail("Preflight attempted an external copy")

    events = []
    monkeypatch.setattr(b, "PREVIOUS", "sha256:" + hashlib.sha256(old).hexdigest())
    monkeypatch.setattr(b, "check_main", check)
    monkeypatch.setattr(b, "verify_archive", archive)
    monkeypatch.setattr(b, "inspect", inspect)
    monkeypatch.setattr(b.subprocess, "run", unexpected)
    monkeypatch.setattr(sys, "argv", ["base_transfer.py", "--preflight"])
    for name, value in {
        "TAG": tag,
        "RUNNER_TEMP": str(tmp_path),
        "ARCHIVE_SHA": "checksum",
        "INDEX_DIGEST": "index",
    }.items():
        monkeypatch.setenv(name, value)
    if fault:
        with pytest.raises(RuntimeError):
            b.main()
        assert events[0] == "main"
        if fault in {"stale", "checksum"}:
            assert len(events) == (1 if fault == "stale" else 2)
    else:
        b.main()
        assert set(events[2:]) == {
            f"docker://{name}:{key}"
            for name in b.PUBLIC
            for key in (b.BASELINE, "latest", tag)
        }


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
    "fault",
    [
        "checksum",
        "digest",
        "platform",
        "subject",
        "duplicate",
        "shared_attestation",
        None,
    ],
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
    if fault == "shared_attestation":
        items[3]["digest"] = items[1]["digest"]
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
        "late_version",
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
        if fault == "late_version" and len(copies) == 2:
            data[targets[1]] = b"other"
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
            if fault in {"late", "late_version"}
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


@pytest.mark.parametrize("tag", ["s6-3.2.0.9", "s6-3.2.01.0", b.BASELINE])
def test_base_version_cannot_regress_or_change_in_place(monkeypatch, tmp_path, tag):
    monkeypatch.setattr(b, "inspect", lambda *_args, **_kwargs: pytest.fail("network"))
    with pytest.raises(RuntimeError, match="newer base"):
        b.transfer(tmp_path, b"new", tag, publish=True)
