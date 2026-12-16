"""A runner receives public, signed receipts. It must never connect to the NAS."""

import io
import zipfile
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from test_nas_archive import HEAD, NOW, SHA, Local, example
from test_release_dispatch import inputs
from test_release_setup import config, fixture, inspect, page

from aio_fleet import nas_archive as nas
from aio_fleet import nas_custody as custody
from aio_fleet import nas_release as local
from aio_fleet import production_publish as publish
from aio_fleet import release_dispatch as dispatch
from aio_fleet import release_gate as gate
from aio_fleet import release_setup as setup
from aio_fleet.evidence_store import EvidenceStore, _canonical
from aio_fleet.promotion import Hold

RUN = 234


def material(tmp_path, monkeypatch):
    store, repo, key, pin, first, second, sign, source = example(tmp_path, monkeypatch)
    settings = config()
    settings["attestor"] = first
    settings["archive"].update(
        kind=nas.ORIGIN, recovery_key=second, policy=nas.FINGERPRINT
    )
    worker = Local()
    receipt = nas.stage(worker, store, repo, key, pin)
    restored = EvidenceStore(tmp_path / "isolated-recovery")
    subject = custody.recover(
        worker, restored, repo, key, receipt, HEAD, SHA, 42, first, second
    )
    proof = custody.bundle._document(store, receipt["proof"])
    response = sign(subject, custody.NAMESPACE)
    record = {"qualification": proof["attestation"], "recovery": response}
    monkeypatch.setattr(
        nas, "local_client", lambda *args: pytest.fail("Runner used storage")
    )
    monkeypatch.setattr(local, "datetime", SimpleNamespace(now=lambda _: NOW))
    return store, repo, key, settings, source, record, proof


def test_approved_runner_replays_only_original_native_zips(tmp_path, monkeypatch):
    store, repo, key, policy, source, record, proof = material(tmp_path, monkeypatch)
    gate.enrolled(repo.name, policy)
    row = local.verify(repo, key, source, policy, SHA, HEAD, RUN, record)
    observed = {"id": RUN, "path": gate.NAS_ARCHIVE, "attempt": 1, "fleet": SHA}
    row["issuer"] = observed
    runner = EvidenceStore(tmp_path / "runner")
    # No inventory, signed proof or image blobs are copied. Recreate them.
    for item in proof["artifacts"].values():
        with store.open(*item) as stream:
            runner.ingest(stream, *item)
    local.replay(runner, repo, key, source, policy, row)
    assert runner.resolve(f"production-{repo.name}-{key}") == tuple(row["envelope"])
    result = publish.verify_local(runner, repo, key, source, policy, row)
    assert result["index"] == proof["index"] and result["custody"] == row
    monkeypatch.setattr(publish, "source_record", lambda *a: (None, source))
    ledger = SimpleNamespace(
        repo=repo,
        data={
            "active": {
                "records": {"source": source, "build": result, "evidence": row},
                "image": None,
            }
        },
    )
    monkeypatch.setattr(
        local, "receipt", lambda *a: pytest.fail("substituted new receipt")
    )
    assert publish.receipt(ledger, policy, SHA, key, RUN) == row
    with pytest.raises(Hold):
        publish.receipt(ledger, policy, SHA, key, RUN + 1)
    with pytest.raises(Hold):
        local.replay(
            runner,
            repo,
            key,
            source,
            policy,
            {**row, "inventory": ["sha256:" + "5" * 64, 123]},
        )
    with pytest.raises(Hold):
        publish.verify_local(
            runner, repo, key, source, policy, {**row, "origin": "restore"}
        )


def test_receipt_issuer_and_approvals(tmp_path, monkeypatch):
    store, repo, key, policy, source, record, _ = material(tmp_path, monkeypatch)
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w") as f:
        f.writestr("local.json", _canonical(record))
    size = raw.tell()
    digest = nas.digest(raw.getvalue())
    raw.seek(0)
    store.ingest(raw, digest, size)
    issuer = {
        "id": RUN,
        "path": gate.NAS_ARCHIVE,
        "attempt": 1,
        "fleet": SHA,
        "artifacts": {
            f"nas-custody-{RUN}-1": {"digest": digest, "size": size, "id": 87}
        },
    }
    calls = []

    def observe(*args):
        calls.append(args)
        return deepcopy(issuer)

    monkeypatch.setattr(local, "observe", observe)
    monkeypatch.setattr(gate, "environment", lambda *args: calls.append(args))
    result = local.receipt(store, repo, key, source, policy, SHA, HEAD, RUN)
    assert result["issuer"] == issuer and result["signed"] == record
    assert (
        calls[0]
        == calls[-1]
        == (RUN, gate.NAS_ARCHIVE, SHA, local.JOBS, {f"nas-custody-{RUN}-1": 65536})
    )
    assert calls[1:3] == [("archive-ingest", 10, RUN), ("archive-recovery", 20, RUN)]
    with pytest.raises(Hold):
        local.receipt(store, repo, key, source, policy, SHA, "a" * 40, RUN)


def test_never_mix_receipts_or_archive_authorities(tmp_path, monkeypatch):
    _, repo, key, policy, source, record, _ = material(tmp_path, monkeypatch)

    def check(data, app=repo, ref=HEAD, revision=SHA, settings=policy):
        local.verify(app, key, source, settings, revision, ref, RUN, data)

    with pytest.raises(Hold, match="Mismatched field evidence"):
        local.verify(
            repo, key, {**source, "base": HEAD}, policy, SHA, HEAD, RUN, record
        )
    for k in ("qualification", "recovery"):
        wrong = deepcopy(record)
        wrong[k]["signature"] = record[
            "recovery" if k == "qualification" else "qualification"
        ]["signature"]
        with pytest.raises(Hold):
            check(wrong)
    for field, value in (
        ("build", 43),
        ("fleet", "1" * 40),
        ("source", "2" * 64),
        ("ledger", "a" * 40),
        ("receipt.versions", "sha256:" + "5" * 64),
        ("receipt.origin", "restore"),
        ("receipt.objects", 4),
        ("receipt.policy", "9" * 64),
    ):
        wrong = deepcopy(record)
        doc = wrong["recovery"]["document"]
        if field.startswith("receipt."):
            doc = doc["receipt"]
        doc[field.split(".")[-1]] = value
        with pytest.raises(Hold):
            check(wrong)
    with pytest.raises(Hold):
        check(record, settings=config())
    with pytest.raises(Hold):
        gate.cloud_target(policy, "read")
    for choice in (
        {"kind": "s3"},
        {"policy": "1" * 64},
        {"recovery_key": policy["attestor"]},
        {"extra": True},
    ):
        local_doc = deepcopy(policy)
        local_doc["archive"].update(choice)
        with pytest.raises(Hold):
            gate.enrolled(repo.name, local_doc)


def test_unraid_mode_forbids_cloud_credentials(tmp_path, monkeypatch):
    _, _, _, policy, _, _, _ = material(tmp_path, monkeypatch)
    data = fixture(policy)
    with pytest.raises(Hold, match="cloud"):
        inspect(policy, data)
    for name, keys in setup.PLACEMENT.items():
        data["/environments/" + name + "/secrets?per_page=100"] = page(
            "secrets", [{"name": k} for k in keys if k != setup.ARCHIVE]
        )
    result = inspect(policy, data)
    assert result["configuration_findings"] == []
    assert all(not env["missing_names"] for env in result["environments"].values())


def test_workflow_contract():
    folder = Path(".github/workflows")
    raw = (folder / "nas-receipt.yml").read_text()
    spec = yaml.safe_load(raw)
    assert spec["permissions"] == {"actions": "read", "contents": "read"}
    assert set(spec[True]) == {"workflow_dispatch"}
    assert set(spec[True]["workflow_dispatch"]["inputs"]) == {
        "app",
        "reservation",
        "build",
        "result",
    }
    assert "secrets." not in raw and "aws-actions" not in raw and "id-token" not in raw
    jobs = spec["jobs"]
    assert set(jobs) == set(local.JOBS)
    assert "environment" not in jobs["preflight"]
    assert "github.run_attempt == 1" in jobs["preflight"]["if"]
    assert "refs/heads/main" in jobs["preflight"]["if"]
    for name, (runner, required) in local.JOBS.items():
        job = jobs[name]
        assert "permissions" not in job and job["runs-on"] == runner
        assert (
            tuple(s["name"] for s in job["steps"] if s.get("name") in required)
            == required
        )
        assert job["steps"][0]["with"] == {"persist-credentials": False}
        cmd = next(
            s for s in job["steps"] if s.get("run", "").endswith("nas_release " + name)
        )
        assert cmd["env"]["SIGNED_RESULT"] == "${{ inputs.result }}"
        assert cmd["env"]["GH_TOKEN"] == "${{ github.token }}"
        assert "inputs." not in cmd["run"]
        if name != "preflight":
            prior = "preflight" if name == "ingest" else "ingest"
            assert job["environment"] == gate.ROLES[name] and job["needs"] == prior
            assert job["if"] == f"needs.{prior}.outputs.pin != ''"
            assert (
                cmd["env"]["REVIEWED_PIN"] == "${{ needs." + prior + ".outputs.pin }}"
            )
    artifact = jobs["restore"]["steps"][-1]
    assert artifact["with"]["path"] == "${{ runner.temp }}/local.json"
    promote = yaml.safe_load((folder / "production-publish.yml").read_text())["jobs"][
        "promote"
    ]
    aws = [s for s in promote["steps"] if s.get("uses", "").startswith("aws-actions/")]
    assert len(aws) == 1 and aws[0]["if"] == "steps.access.outputs.role != ''"


def test_three_reviews_and_promotion_restore(tmp_path, monkeypatch):
    store, repo, key, policy, source, record, proof = material(tmp_path, monkeypatch)
    ledger = SimpleNamespace(
        head=HEAD,
        repo=repo,
        data={"active": {"records": {"source": source}, "image": None}},
    )
    output = tmp_path / "outputs"
    for name, value in {
        "APP": repo.name,
        "RESERVATION": key,
        "BUILD_RUN": "42",
        "SIGNED_RESULT": _canonical(record).decode(),
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_OUTPUT": str(output),
    }.items():
        monkeypatch.setenv(name, value)
    approvals = []

    def authorize(app, workflow, role, *, approved=False):
        assert app == repo.name and workflow in (gate.WORKFLOW, gate.NAS_ARCHIVE)
        approvals.append((role, approved))
        return policy, SHA, RUN if workflow == gate.NAS_ARCHIVE else RUN + 1

    monkeypatch.setattr(gate, "gate", authorize)
    monkeypatch.setattr(gate, "environment", lambda *a: approvals.append(a))
    monkeypatch.setattr(local, "Ledger", lambda item: ledger)
    monkeypatch.setattr(dispatch, "Ledger", lambda item: ledger)
    monkeypatch.setattr(local, "stable", lambda *a: None)
    original = custody.field.inspect_run

    def inspect_run(target, *args):
        for pin in proof["artifacts"].values():
            with store.open(*pin) as data:
                target.ingest(data, *pin)
        return original(target, *args)

    monkeypatch.setattr(custody.field, "inspect_run", inspect_run)
    local.main("preflight")
    assert approvals == [("ingest", False), ("restore", False)]
    pin = output.read_text().strip().removeprefix("pin=")
    monkeypatch.setenv("REVIEWED_PIN", "0" * 64)
    for stage in ("ingest", "restore"):
        with pytest.raises(Hold, match="Different local recovery"):
            local.main(stage)
    assert not (tmp_path / "local.json").exists()
    monkeypatch.setenv("REVIEWED_PIN", pin)
    local.main("ingest")
    assert output.read_text().splitlines() == ["pin=" + pin] * 2
    local.main("restore")
    assert ("archive-ingest", 10, RUN) in approvals and ("restore", True) in approvals
    assert (tmp_path / "local.json").read_bytes() == _canonical(record)
    row = local.verify(repo, key, source, policy, SHA, HEAD, RUN, record)
    row["issuer"] = {"id": RUN, "path": gate.NAS_ARCHIVE, "attempt": 1, "fleet": SHA}
    for name, value in {
        **inputs("promote"),
        "RESERVATION": key,
        "ARCHIVE_RUN": str(RUN),
        "REVIEWED_HEAD": HEAD,
        "REVIEWED_PIN": local.transaction(row),
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(publish, "source_record", lambda *args: (None, source))
    monkeypatch.setattr(local, "receipt", lambda *args: row)
    monkeypatch.setattr(
        gate, "cloud_target", lambda *a, **kw: pytest.fail("Unexpected cloud role")
    )
    monkeypatch.setattr(
        dispatch, "Vault", lambda *a: pytest.fail("Unexpected cloud client")
    )
    monkeypatch.setenv("FLEET_ARCHIVE_CONFIG", "stale")
    with pytest.raises(Hold, match="cloud credentials"):
        dispatch.main("access")
    monkeypatch.delenv("FLEET_ARCHIVE_CONFIG")
    dispatch.main("access")
    assert "role=" not in output.read_text()
    monkeypatch.setenv("REVIEWED_PIN", "4" * 64)
    with pytest.raises(Hold, match="receipt changed"):
        dispatch.main("restore")
    monkeypatch.setenv("REVIEWED_PIN", local.transaction(row))
    dispatch.main("restore")
    assert dispatch.store().resolve(f"production-{repo.name}-{key}") == tuple(
        row["envelope"]
    )
    assert approvals[-1] == ("read", True)


def test_expired_build_cannot_be_replaced_or_rebuilt(tmp_path, monkeypatch):
    _, repo, key, policy, source, record, _ = material(tmp_path, monkeypatch)
    row = local.verify(repo, key, source, policy, SHA, HEAD, RUN, record)

    def expired(*args):
        raise Hold("Artifacts unavailable")

    monkeypatch.setattr(custody.field, "observe", expired)
    target = EvidenceStore(tmp_path / "empty-replay")
    with pytest.raises(Hold, match="Artifacts unavailable"):
        local.replay(target, repo, key, source, policy, row)
    assert not any((target.root / "bindings").iterdir())
