"""Shadow .896 only. No deployment, ledger, Git, credentials or network.

Exercise Fleet's scope, decision and reconciliation against simulated services.
A supplied build must identify the complete inspected image. Fixtures are not
release evidence. The external offline replay may also exercise byte transfer.
"""

import json
import os
import re
import socket
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_release_sequence import fields, reviews

from aio_fleet import release_sequence as seq
from aio_fleet.journal import transaction
from aio_fleet.promotion import Hold

APP = "gbrain-aio"
VERSION = "v0.60.896.0-aio.1"
UPSTREAM = "ac4cc1fa0d138b966bac9da7f0a27e9d7d8327df"
BASE = "fbecfcf82dbc362fdf0d02cb04c4d2e62bf6e2f9"
FLEET = "c2590c8782ee83fb0e50d8db1aa6c6ffc8d175ba"
SHADOW = {
    "source": "f3b737beea84f0d81f1a5fef4527c586acbf6ac3",
    "tree": "54d57ccff3221ed112d779490f889efcdc2e2949",
    "controller": "2f51ee3738bbb848170d798fe3a13afa384b70fb",
}
XML = "sha256:96d091be6ae5d94254ebf65c87ed0e2f4b3fce880d86d04dc8fd332673e723e1"
PRIOR = "sha256:a7edd724597efff818dc87b4a17b8af328d930c96485ceb9b3c8907f447aa7cc"


def fixture():
    return {
        **SHADOW,
        "version": VERSION,
        "build_run": 42,
        **{
            k: seq.digest(("fixture-" + k).encode())
            for k in ("config", "manifest", "index")
        },
    }


def candidate():
    path = os.environ.get("SHADOW_METADATA")
    if path is None:
        return fixture()
    file = Path(path)
    assert file.is_file() and not file.is_symlink() and file.stat().st_size <= 65536
    doc = json.loads(file.read_bytes())
    assert doc["version"] == VERSION
    for name, expected in SHADOW.items():
        assert doc[name] == expected
    assert type(doc["build_run"]) is int and doc["build_run"] > 0
    digests = ("manifest", "config", "index")
    for name in digests:
        assert re.fullmatch("sha256:[a-f0-9]{64}", doc[name])
    assert len({doc[name] for name in digests}) == 3 and doc["index"] != PRIOR
    return doc


def test_shadow_metadata_binding(monkeypatch, tmp_path):
    path = tmp_path / "image.json"
    monkeypatch.setenv("SHADOW_METADATA", str(path))
    data = fixture()
    path.write_text(json.dumps(data))
    assert candidate() == data
    for field, invalid in (
        ("version", "v0.60.893.0-aio.1"),
        ("source", BASE),
        ("tree", "1" * 40),
        ("controller", FLEET),
        ("manifest", data["config"]),
        ("config", ""),
        ("index", PRIOR),
        ("build_run", True),
    ):
        path.write_text(json.dumps({**data, field: invalid}))
        with pytest.raises(AssertionError):
            candidate()


def test_shadow_approval(monkeypatch):
    simulate(monkeypatch)


def simulate(monkeypatch, transfer=None):
    def forbidden(*a, **kw):
        pytest.fail("Unexpected external operation in rehearsal")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(seq.publish, "publish", forbidden)
    monkeypatch.setattr(seq.listing, "execute", forbidden)
    image = candidate()
    index = image["index"]
    changes = {"gbrain-aio.xml": XML}
    key = transaction({"simulation": image, "base": BASE, "changes": changes})
    print(
        "Shadow only",
        image["build_run"],
        image["source"],
        index,
        "metadata",
        transaction(image),
    )
    state = {
        "main_sha": image["source"],
        "version": VERSION,
        "upstream_sha": UPSTREAM,
        "catalog_assets": changes,
    }
    targets = {name: PRIOR for name in ("dockerhub", "ghcr")}
    source = {"base": BASE, "state": state, "previous": dict(targets)}
    records = {"source": source}
    active = {"id": key, "records": records, "verified": False, "image": None}
    ledger = SimpleNamespace(
        repo=SimpleNamespace(name=APP),
        data={"active": active},
        head="1" * 40,
        _remote=lambda: "1" * 40,
    )
    doc = {"channels": {APP: {"route": "sealed"}}}
    timestamp = fields.NOW.isoformat()
    report = {**image, "index": index, "reservation": key, "measured_at": timestamp}
    row = {
        "app": APP,
        "build": image["build_run"],
        "fleet": FLEET,
        "reservation": key,
        "index": index,
        "source": transaction(source),
        "report": transaction(report),
        "issuer": {"completed": timestamp},
    }
    catalog = {"base": "2" * 40, "number": 7, "files": changes}
    release = {"version": VERSION, "commit": image["source"]}
    monkeypatch.setattr(seq.publish, "source_record", lambda *a: ({}, source))
    monkeypatch.setattr(seq.publish, "current_time", lambda: fields.NOW)
    monkeypatch.setattr(seq.listing, "expected", lambda *a: release)
    monkeypatch.setattr(seq.chain, "tip", lambda *a: catalog["base"])
    # The owner and smoke run IDs are local sequence numbers only.
    owner = image["build_run"] + 10
    plan = seq.scope(
        ledger, doc, FLEET, owner, key, report, row, catalog["base"], changes
    )
    data, lookup = reviews(plan)

    def read(url):
        return lookup(url.replace(f"/runs/{owner}", "/runs/42"))

    data["/actions/runs/42"]["head_sha"] = FLEET
    approval = data["/actions/runs/42/approvals"][0]

    def next_step(candidate_report=report, scope=plan):
        seq.decision(scope, read)
        return seq.reconcile(ledger, doc, scope, candidate_report)

    approval["state"] = "rejected"
    with pytest.raises(Hold):
        next_step()
    approval["state"] = "approved"
    for field in ("source", "config", "manifest", "version", "index"):
        with pytest.raises(Hold):
            next_step({**report, field: None})
    replaced = {**image, "manifest": seq.digest(b"substituted candidate")}
    changed = "sha256:" + transaction({"shadow": replaced, "scope": key})
    with pytest.raises(Hold):
        next_step({**report, **replaced, "index": changed})
    with pytest.raises(Hold):
        next_step(scope={**plan, "index": changed})
    assert set(targets.values()) == {PRIOR}
    step = next_step()
    assert step.operation == "promote"
    seq.publish.match_approval(row, step.pin)
    assert set(plan["destinations"]) == set(targets)
    if transfer is not None:
        transfer(plan, next_step, state, approval, monkeypatch, PRIOR, image)
    for name in plan["destinations"]:
        targets[name] = plan["index"]
    assert set(targets.values()) == {index}
    records.update(build={"custody": row}, evidence=row, distribution=dict(targets))
    active["image"] = {"index": index, "source": image["source"]}

    def observe(*args):
        if any(value != index for value in targets.values()):
            raise Hold("shadow registry drift")
        return {"index": index}

    monkeypatch.setattr(seq.public, "live", observe)
    targets["ghcr"] = PRIOR
    with pytest.raises(Hold, match="registry drift"):
        next_step()
    targets["ghcr"] = index
    assert next_step().operation == "await-smoke"
    records.update(
        smoke={"run": {"id": owner + 1, "fleet": FLEET}}, github_release=release
    )
    monkeypatch.setattr(seq, "proposal", lambda *a: ("finish", 7))
    delivered = False

    def listing(*args):
        if not delivered:
            raise seq.PendingScan("synthetic pre-merge scan")
        return {"catalog": catalog, "feed": {"updated": 2, "version": VERSION}}

    monkeypatch.setattr(seq.listing, "prepare", listing)
    before = transaction(ledger.data)
    for _ in range(2):
        assert next_step().operation == "await-scan"
    assert transaction(ledger.data) == before
    delivered = True
    approval["state"] = "rejected"
    with pytest.raises(Hold):
        next_step()
    approval["state"] = "approved"
    finish = next_step()
    assert finish.operation == "finish" and finish.pin == seq.listing.pin(
        "finish", listing()
    )
    records["listing"] = listing()
    ledger.data.update(active=None, last=active, floor=VERSION)
    assert next_step().operation == "closed"
    print(
        "Rejected denied and substituted inputs. Verified simulated drift hold, catalog wait, revocation and closure."
    )
    assert set(targets.values()) == {index}
