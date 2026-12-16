import json
import re
from copy import deepcopy
from pathlib import Path

import pytest
import yaml
from test_locked_archive import CONFIG, POLICY, Service
from test_release_gate import settings

from aio_fleet import archive_drill as drill
from aio_fleet import archive_stack as stack
from aio_fleet.promotion import Hold

SOURCE = 42


def service(purpose):
    s = Service(purpose)
    s.prefix = f"fleet/v1/drills/{POLICY}/"
    return s


def test_principals_have_separate_object_boundaries():
    for side in ("primary", "backup"):
        template = stack.render(CONFIG, side)
        statements = template["Resources"]["Boundary"]["Properties"]["PolicyDocument"][
            "Statement"
        ]
        names = {row["Sid"]: row for row in statements}
        readers = names["OnlyArchiveReaders"]
        assert readers["Effect"] == "Deny" and readers["Principal"] == "*"
        assert set(readers["Action"]) == {
            "s3:GetObject",
            "s3:GetObjectVersion",
            "s3:GetObjectVersionForReplication",
        }
        allowed = readers["Condition"]["ArnNotEquals"]["aws:PrincipalArn"]
        account = CONFIG[side]["account"]
        expect = "arn:aws:iam::" + account + ":role/aio-fleet-evidence-"
        if side == "backup":
            assert allowed == [expect + "restore", expect + "rescue"]
            assert names["NoDirectUploads"]["Effect"] == "Deny"
            assert (
                names["DenyOtherReplicationWriters"]["Condition"]["ArnNotEquals"]
                == names["OnlyNamedReplicationRole"]["Condition"]["ArnEquals"]
            )
        else:
            assert allowed == [
                expect + "ingest",
                expect + "read",
                expect + "replication",
            ]
            assert names["OnlyIngestMayUpload"]["Condition"]["ArnNotEquals"] == {
                "aws:PrincipalArn": expect + "ingest"
            }
            assert names["NoReplicationIntoPrimary"]["Effect"] == "Deny"
            assert names["NoUnconditionalWrites"]["Condition"] == {
                "Null": {"s3:if-none-match": "true"}
            }


def test_conditional_write_and_independent_backup_without_primary(
    tmp_path, monkeypatch, capsys
):
    writer = service("ingest")
    primary = service("read")
    backup = service("restore")
    rescue = service("rescue")
    first = drill.exercise(writer.open(), SOURCE)
    assert len(writer.uploads) == 1 and first["bytes"] < 256
    assert drill.exercise(writer.open(), SOURCE) == first and len(writer.uploads) == 1
    primary.items = deepcopy(writer.items)
    backup.items = deepcopy(primary.items)
    assert (
        drill.exercise(primary.open(), SOURCE)["version_hash"] == first["version_hash"]
    )
    primary.items.clear()
    writer.items.clear()
    observed = drill.exercise(backup.open(), SOURCE)
    assert observed["reader"] == "restore" and observed["marker"] == first["marker"]
    rescue.items = deepcopy(backup.items)
    backup.items.clear()

    def session(cfg, pin, purpose, who):
        assert (cfg, pin, purpose, who) == (CONFIG, POLICY, "rescue", "fleet-42-1")
        return rescue.open()

    monkeypatch.setattr(drill, "Vault", session)
    file = tmp_path / "private.json"
    file.write_text(json.dumps(CONFIG))
    args = [str(file), POLICY, "fleet-42-1", str(SOURCE)]
    drill.rescue([*args, observed["version_hash"]])
    assert "Verified independent rescue" in capsys.readouterr().out
    with pytest.raises(Hold, match="Different replica"):
        drill.rescue([*args, "other"])
    assert not any(s.uploads for s in (primary, backup, rescue))
    with pytest.raises(Hold, match="path"):
        rescue.open()._fetch(None, "../other", ("sha256:" + "a" * 64, 2))


@pytest.mark.parametrize(
    "fault",
    [
        "retention",
        "expiring",
        "replication",
        "bytes",
        "race",
        "null",
        "short",
        "marker",
        "mismatch",
        "encryption",
    ],
)
def test_marker_never_accepts_invalid_replica(fault):
    source = service("ingest")
    drill.exercise(source.open(), SOURCE)
    reader = service("restore")
    reader.items = source.items
    reader.fault = fault
    with pytest.raises(Hold):
        drill.exercise(reader.open(), SOURCE)


def document():
    doc = settings()
    doc["archive"]["policy"] = POLICY
    return doc


@pytest.mark.parametrize(
    "action,previous,source",
    [
        ("inspect", "", 99),
        ("lock", "", 99),
        ("verify", "42", 42),
        ("lock", "42", 0),
        ("verify", "99", 0),
        ("verify", "0", 0),
        ("verify", "", 0),
        ("replace", "", 0),
        ("verify", "2/../x", 0),
    ],
)
def test_only_explicit_drill_operations(action, previous, source):
    data = {"DRILL_POLICY": POLICY, "DRILL_ACTION": action, "DRILL_SOURCE": previous}
    if source:
        assert drill.select(document(), data, 99) == (source, action)
    else:
        with pytest.raises(Hold):
            drill.select(document(), data, 99)
    with pytest.raises(Hold):
        drill.select(document(), {**data, "DRILL_POLICY": "0" * 64}, 99)
    with pytest.raises(Hold):
        drill.select({"archive": None}, data, 99)


def test_workflow_boundary():
    text = Path(drill.gate.DRILL).read_text()
    doc = yaml.safe_load(text)
    assert set(doc[True]) == {"workflow_dispatch"}
    assert doc[True]["workflow_dispatch"]["inputs"]["operation"]["default"] == "inspect"
    assert set(re.findall(r"secrets\.([A-Z0-9_]+)", text)) == {"FLEET_ARCHIVE_CONFIG"}
    assert not any(
        s in text
        for s in (
            "DOCKER",
            "packages:",
            "FLEET_EDITOR",
            "FLEET_LEDGER",
            "vars.FLEET_ARCHIVE_CONFIG",
        )
    )
    jobs = doc["jobs"]
    assert set(jobs) == {"preflight", "ingest", "read", "restore"}
    assert (
        "secrets." not in str(jobs["preflight"])
        and "environment" not in jobs["preflight"]
    )
    assert doc["permissions"] == {"actions": "read", "contents": "read"}
    assert "inputs.operation == 'lock'" in jobs["ingest"]["if"]
    assert "needs.ingest.result == 'success'" in jobs["read"]["if"]
    assert "needs.read.result == 'success'" in jobs["restore"]["if"]
    for p, name in stack.ROLES.items():
        job = jobs[p]
        assert job["environment"] == name
        assert job["permissions"] == {**doc["permissions"], "id-token": "write"}
        assert all(
            re.fullmatch("[^@]+@[0-9a-f]{40}", step["uses"])
            for step in job["steps"]
            if "uses" in step
        )
        assert job["steps"][0]["with"]["persist-credentials"] is False
        assert job["steps"][-3]["id"] == "access"
        assert "allowed-account-ids" in job["steps"][-2]["with"]
        assert job["steps"][-1]["run"].endswith("exercise " + p)
        assert all("if" not in step for step in job["steps"])
    for path in (drill.gate.ARCHIVE, drill.gate.WORKFLOW):
        raw = Path(path).read_text()
        assert "vars.FLEET_ARCHIVE_CONFIG" not in raw
        assert "secrets." not in str(yaml.safe_load(raw)["jobs"]["preflight"])


def test_authorization_and_replay(monkeypatch, tmp_path, capsys):
    env = {
        "DRILL_SOURCE": "",
        "DRILL_POLICY": POLICY,
        "DRILL_ACTION": "inspect",
        "GITHUB_OUTPUT": str(tmp_path / "output"),
        "FLEET_ARCHIVE_CONFIG": json.dumps(CONFIG),
    }
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(drill, "policy", document)
    monkeypatch.setattr(drill.gate, "check_root", lambda: None)
    monkeypatch.setattr(drill.gate, "main_rules", lambda: None)
    monkeypatch.setattr(
        drill.gate, "check_context", lambda path, env: ("a" * 40, SOURCE)
    )
    observed = []
    monkeypatch.setattr(drill.gate, "environment", lambda *args: observed.append(args))
    drill.hosted("preflight", "none")
    assert len(observed) == 3 and all(len(r) == 2 for r in observed)
    for p in stack.ROLES:
        with pytest.raises(Hold):
            drill.hosted("exercise", p)
    monkeypatch.setenv("DRILL_ACTION", "lock")
    writer = service("ingest")
    primary = service("read")
    services = {"ingest": writer, "read": primary}
    monkeypatch.setattr(drill, "Vault", lambda cfg, pin, p, who: services[p].open())
    drill.hosted("access", "ingest")
    assert not writer.uploads
    drill.hosted("exercise", "ingest")
    assert observed[-1] == ("archive-ingest", 10, SOURCE)
    version = Path(env["GITHUB_OUTPUT"]).read_text().split("version=")[-1].strip()
    primary.items = deepcopy(writer.items)
    monkeypatch.setenv("PRIMARY_VERSION_HASH", "different")
    with pytest.raises(Hold):
        drill.hosted("exercise", "read")
    monkeypatch.setenv("PRIMARY_VERSION_HASH", version)
    drill.hosted("exercise", "read")
    assert observed[-1] == ("registry-publish", drill.gate.REGISTRY, SOURCE)
    monkeypatch.setenv("DRILL_ACTION", "verify")
    monkeypatch.setenv("DRILL_SOURCE", "12")
    with pytest.raises(Hold):
        drill.hosted("access", "ingest")
    assert len(writer.uploads) == 1
    assert "Verified archive drill" in capsys.readouterr().out
