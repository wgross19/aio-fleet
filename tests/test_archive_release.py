import json
import re
import zipfile
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from test_field_evidence import filled, generate, setup
from test_locked_archive import CONFIG, KEY, POLICY, Service, bundle

from aio_fleet import archive_release as ar
from aio_fleet.evidence_store import EvidenceStore
from aio_fleet.promotion import Hold
from aio_fleet.qualified_transfer import digest
from aio_fleet.release_gate import cloud_target

FLEET = "f" * 40


def test_isolated_two_account_workflow():
    raw = Path(ar.ARCHIVE).read_text()
    flow = yaml.safe_load(raw)
    assert re.findall(r"secrets\.([A-Z0-9_]+)", raw) == ["FLEET_ARCHIVE_CONFIG"] * 4
    assert "secrets." not in str(flow["jobs"]["preflight"])
    assert set(flow[True]) == {"workflow_dispatch"}
    assert all(
        value not in raw
        for value in (
            "vars.FLEET_ARCHIVE_CONFIG",
            "docker ",
            "packages:",
            "actions/cache",
            "continue-on-error",
        )
    )
    assert flow["permissions"] == {"contents": "read", "actions": "read"}
    jobs = flow["jobs"]
    assert set(jobs) == set(ar.JOBS) and "environment" not in jobs["preflight"]
    assert (
        jobs["ingest"]["needs"] == "preflight" and jobs["restore"]["needs"] == "ingest"
    )
    for name, job in jobs.items():
        if name != "preflight":
            assert job["permissions"] == {
                "contents": "read",
                "actions": "read",
                "id-token": "write",
            }
            assert job["environment"] == ar.ROLES[name]
            assume = next(
                i
                for i, s in enumerate(job["steps"])
                if s.get("uses", "").startswith("aws-actions/")
            )
            assert job["steps"][assume - 1]["id"] == "access"
            assert "allowed-account-ids" in job["steps"][assume]["with"]
        steps = job["steps"]
        assert (
            tuple(s.get("name") for s in steps if s.get("name") in ar.JOBS[name][1])
            == ar.JOBS[name][1]
        )
        for step in steps:
            assert "if" not in step
            if "uses" in step:
                assert re.fullmatch("[^@]+@[0-9a-f]{40}", step["uses"])
            if step.get("uses", "").startswith("actions/checkout"):
                assert (
                    step["with"]["persist-credentials"] is False
                    and "repository" not in step["with"]
                )
            if "run" in step:
                assert chr(36) + "{{" not in step["run"]
    assert "id-token:" not in str(jobs["preflight"])


def test_complete_archive_jobs_and_scoped_custody(tmp_path, monkeypatch):
    raw, repo, key, envelope, proof, objects = bundle(tmp_path)
    public, sign = generate(tmp_path)
    _, source, build = setup(repo.name)
    with raw.open(*envelope) as f:
        doc = json.load(f)
    with raw.open(*proof) as f:
        facts = json.load(f)
    source["previous"] = doc["previous"]
    tag = "v1.1.1-aio.1"
    platform = "linux/amd64"
    prior = doc["previous"]["dockerhub"]
    source["indexes"] = {
        "latest": prior,
        tag: prior,
        "v1.1.0-aio.1": "sha256:" + "7" * 64,
    }
    source["history"][tag][platform] = facts["attestation"]["document"]["platforms"][
        platform
    ]["upgrades"][tag]["from"]
    build.update(
        index=doc["index"],
        platforms=doc["qualification"]["candidate"],
        size=doc["size"],
        artifacts=facts["artifacts"],
    )
    now = datetime.now(UTC) - timedelta(minutes=1)
    build["identity"].update(
        fleet=FLEET, completed=(now - timedelta(minutes=5)).isoformat()
    )
    observation = filled(repo, source, build)
    observation["measured_at"] = now.isoformat()
    signed = sign(observation)
    ledger = SimpleNamespace(data={"active": {"records": {"source": source}}})
    monkeypatch.setattr(ar, "Ledger", lambda _: ledger)
    monkeypatch.setattr(ar, "stable", lambda *args: source["state"])
    policy = {
        "attestor": public,
        "archive": {"policy": POLICY, "ingest": 7, "restore": 8},
    }
    monkeypatch.setattr(ar, "gate", lambda *args, **kwargs: (policy, FLEET, 77))

    def collect(store, *args):
        keep = [x for x in objects if x not in (envelope, proof) and x[0] != prior]
        for pin in keep:
            with raw.open(*pin) as f:
                store.ingest(f, *pin)
        return build, keep

    monkeypatch.setattr(ar, "inspect_run", collect)

    def read(ref):
        key = prior if ref in ("latest", tag) else ref
        return (raw.root / "objects" / key[7:]).read_bytes()

    def verify_object(key, size, *, retain=None):
        with raw.open(key, size) as stream:
            if retain is not None:
                retain.ingest(stream, key, size)

    def clients(app, access, guard):
        assert app == repo.name and isinstance(access, ar.Anonymous) and not guard()
        return [
            SimpleNamespace(read=read, verify_object=verify_object) for _ in range(2)
        ]

    monkeypatch.setattr(ar.previous_image, "endpoints", clients)
    ingest = tmp_path / "in"
    backup = tmp_path / "out"
    ingest.mkdir()
    backup.mkdir()
    for k, v in {
        "RUNNER_TEMP": str(ingest),
        "APP": repo.name,
        "RESERVATION": KEY,
        "BUILD_RUN": "42",
        "SIGNED_RESULT": json.dumps(signed),
        "FLEET_ARCHIVE_CONFIG": json.dumps(CONFIG),
        "GITHUB_OUTPUT": str(tmp_path / "step"),
    }.items():
        monkeypatch.setenv(k, v)
    writer = Service()
    reader = Service("restore")

    def vault(cfg, fp, purpose, session):
        assert cfg == CONFIG and fp == POLICY and session == "fleet-77-1"
        return {"ingest": writer, "restore": reader}[purpose].open()

    monkeypatch.setattr(ar, "Vault", vault)
    ar.main("preflight")
    ar.main("stage")
    assert not writer.uploads
    ar.main("ingest")
    rows = dict(
        row.split("=", 1) for row in (tmp_path / "step").read_text().splitlines()
    )
    assert "111111111111" in rows["role"] and rows["root"].startswith("sha256:")
    reader.items = deepcopy(writer.items)
    writer.items.clear()
    monkeypatch.setenv("RUNNER_TEMP", str(backup))
    monkeypatch.setenv("INVENTORY", rows["root"])
    monkeypatch.setenv("INVENTORY_SIZE", rows["size"])
    monkeypatch.delenv("SIGNED_RESULT")
    ar.main("backup")
    ar.main("restore")
    result = json.loads((backup / "custody.json").read_bytes())
    assert result["origin"] == "restore" and result["objects"] == len(reader.reads)
    assert result["inventory"] == [rows["root"], int(rows["size"])]
    assert "222222222222" in (tmp_path / "step").read_text()
    with zipfile.ZipFile(backup / "result.zip", "w") as file:
        file.write(backup / "custody.json", "custody.json")
    packet = (backup / "result.zip").read_bytes()
    monkeypatch.setattr(
        ar,
        "observe",
        lambda *args: {"artifacts": {"custody-77-1": {"digest": digest(packet)}}},
    )
    monkeypatch.setattr(ar, "download", lambda *_: backup / "result.zip")
    approvals = []
    monkeypatch.setattr(ar, "environment", lambda *args: approvals.append(args))
    record = ar.custody(
        EvidenceStore(tmp_path / "check"), repo, key, source, policy, FLEET, 77
    )
    assert record["inventory"] == result["inventory"]
    assert approvals == [("archive-ingest", 7, 77), ("archive-recovery", 8, 77)]
    for field in result:
        bad = {
            **result,
            field: 0 if field in ("objects", "build", "archive") else "wrong",
        }
        with pytest.raises(Hold):
            ar._custody(bad, repo, key, source, policy, FLEET, 77)


def test_archive_policy_pin_checked_before_role_assumption(monkeypatch, tmp_path):
    monkeypatch.setenv("FLEET_ARCHIVE_CONFIG", json.dumps(CONFIG))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "env"))
    with pytest.raises(Hold):
        cloud_target({"archive": {"policy": "3" * 64}}, "ingest", export=True)
    assert not (tmp_path / "env").exists()
