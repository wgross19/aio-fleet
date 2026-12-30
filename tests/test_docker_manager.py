"""Use disposable identities and synthetic traces only. No daemon or release access."""

import shutil
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace

import pytest
from test_field_evidence import NOW, filled, generate, setup

from aio_fleet import docker_manager as dm
from aio_fleet import field_evidence as field
from aio_fleet import previous_image, production_publish
from aio_fleet.evidence_store import EvidenceStore, _canonical
from aio_fleet.promotion import Hold
from aio_fleet.qualified_transfer import digest


def stamp(doc, sign):
    payload = dm.aggregate(doc)
    host = doc["docker_man"]
    host["receipt"] = dm.pin(payload)
    host["signature"] = sign(payload, dm.REPLAY)["signature"]


def review(trial, doc=None):
    return production_publish.reviewed_state(
        trial.repo, trial.source, trial.build, doc or trial.doc, recovering=False
    )


@pytest.fixture(scope="module")
def trial(tmp_path_factory):
    folder = tmp_path_factory.mktemp("reference")
    store = EvidenceStore(folder / "store")
    key, sign = generate(tmp_path_factory.mktemp("native"))
    collector, seal = generate(tmp_path_factory.mktemp("replay"))
    repo, source, build = setup("gbrain-aio")
    doc = filled(repo, source, build)
    layers = ["sha256:" + c * 64 for c in "ab"]
    config, size = store.receipt({"rootfs": {"diff_ids": layers}})
    build.update(
        facts={dm.CPU: dict(config=config, subject=build["platforms"][dm.CPU])}
    )
    build["identity"].update(attempt=1, fleet="1" * 40)
    tree, inventory = dm.profile()
    cases = {
        k: {name: dm.pin({"case": k, "part": name}) for name in dm.TRACE}
        for k in inventory
    }
    native = dict(
        version=build["version"],
        app=repo.github_repo,
        source=build["source"],
        platform=dm.CPU,
        harness=tree,
        engine="28.1.2",
        interface=dm.pin({"test": True}),
        cases=cases,
        measured_at=(NOW - timedelta(days=1)).isoformat(),
        expires=(NOW + timedelta(days=1)).isoformat(),
    )
    raw = _canonical(sign(native, dm.REFERENCE))
    reference = digest(raw)
    path = folder / "references"
    path.mkdir()
    (path / (reference[7:] + ".json")).write_bytes(raw)
    root = folder / "v1"
    shutil.copytree(dm.ROOT, root)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(dm, "ROOT", root)
        patch.setattr(dm, "APPROVALS", {build["source"]: (reference, key, collector)})
        patch.setattr(production_publish, "current_time", lambda: NOW)
        form = field.challenge(repo, source, build)
        form["platforms"] = doc["platforms"]
        form["measured_at"] = NOW.isoformat()
        manager = form["docker_man"]
        manager.update(
            checks=dict.fromkeys(dm.CHECKS, "passed"),
            supplement={k: dm.pin({"trial": k}) for k in manager["supplement"]},
            config_size=size,
            layers=dm.pin({"layers": layers}),
        )
        now = int(NOW.timestamp()) - 1000
        for k, case in manager["cases"].items():
            case.update(mutations=8, trace=cases[k])
            for name, row in case["launches"].items():
                row.update(
                    id=dm.pin({"k": k, "phase": name}),
                    start=now,
                    end=now + 20,
                    ready=4,
                    stop=3,
                    peak=10000,
                )
                now += 21
        stamp(form, seal)
        yield SimpleNamespace(
            repo=repo,
            source=source,
            build=build,
            doc=form,
            native=native,
            store=store,
            seal=seal,
            sign=sign,
        )


def test_protected_replay(trial):
    state = review(trial)
    t = trial
    assert len(_canonical(t.doc)) <= 48000
    assert "unraid" not in t.doc["docker_man"]
    assert state["receipts"][dm.CPU]["manager"]["mode"] == "dind_compat"
    proof = {
        **t.build,
        "approved_source": t.source,
        "attestation": {"document": t.doc},
        "measured_at": t.doc["measured_at"],
    }
    envelope = {k: t.build[k] for k in ("repo", "index", "build_run", "reservation")}
    envelope["qualification"] = state
    previous_image._manager_replay(t.store, envelope, proof)
    state["receipts"][dm.CPU]["manager"]["receipt"] = dm.pin({})
    with pytest.raises(Hold):
        previous_image._manager_replay(t.store, envelope, proof)
    with pytest.raises(Hold):
        field.measurements(
            t.repo, t.source, t.build, t.doc, NOW, {"attestor": "private"}
        )


@pytest.mark.parametrize(
    "change",
    [
        "mode",
        "revision",
        "extra",
        "missing",
        "xml_source",
        "expected",
        "argv",
        "fields",
        "xml",
        "engine",
        "runtime",
        "ready",
        "stop",
        "peak",
        "start",
        "id",
        "duplicated",
        "mutations",
        "unraid",
        "port_conflict",
        "custom_owner",
        "evidence",
        "reference",
        "signature",
        "receipt",
        "unsigned",
        "controller",
        "workload",
        "interrupted_migration",
        "freshness",
        "receipt_reuse",
    ],
)
def test_drift_even_with_fresh_signature(trial, change):
    doc = deepcopy(trial.doc)
    host = doc["docker_man"]
    case = host["cases"]["02"]
    row = case["launches"]["edit"]
    if change in ("mode", "reference", "controller", "unraid"):
        host[change] = "native"
    elif change in ("revision", "xml_source", "expected", "mutations"):
        case[change] = 0
    elif change in dm.TRACE:
        case["trace"][change] = dm.pin({})
    elif change in row:
        row[change] = -1
    elif change == "extra":
        host["cases"]["13"] = case
    elif change == "missing":
        del host["cases"]["12"]
    elif change == "duplicated":
        row["id"] = case["launches"]["verify"]["id"]
    elif change in host["checks"]:
        host["checks"][change] = "skipped"
    elif change == "workload":
        doc["platforms"][dm.CPU]["workload"]["errors"] = 1
    elif change == "interrupted_migration":
        doc["platforms"][dm.CPU]["stateful"][change] = "failed"
    elif change == "freshness":
        doc["measured_at"] = (NOW - timedelta(hours=80)).isoformat()
    elif change == "evidence":
        doc["evidence"] = dm.pin({})
    elif change == "receipt_reuse":
        doc["platforms"][dm.CPU]["stateful"]["receipt"] = host["receipt"]
    stamp(doc, trial.sign if change == "signature" else trial.seal)
    if change == "receipt":
        host["receipt"] = dm.pin({})
    if change == "unsigned":
        host["signature"] = None
    if change == "receipt_reuse":
        # A pasted receipt invalidates the full-report binding.
        host["receipt"] = doc["platforms"][dm.CPU]["stateful"]["receipt"]
    with pytest.raises(Hold):
        review(trial, doc)


@pytest.mark.parametrize(
    "issue",
    [
        "expired",
        "same_key",
        "wrong_source",
        "unsigned",
        "wrong_tree",
        "absent",
        "different_engine",
        "unapproved",
        "duplicate",
    ],
)
def test_reference(trial, issue, monkeypatch):
    t = trial
    native = deepcopy(t.native)
    _, key, collector = dm.selection(t.build)
    if issue == "expired":
        native["expires"] = (NOW - timedelta(minutes=1)).isoformat()
    if issue == "wrong_tree":
        native["harness"] = dm.pin({})
    if issue == "wrong_source":
        native["source"] = "c" * 40
    if issue == "same_key":
        collector = key
    if issue == "different_engine":
        native["engine"] = "29.0.1"
    env = t.sign(native, dm.REFERENCE)
    if issue == "unsigned":
        env["signature"] = None
    data = _canonical(env)
    if issue == "duplicate":
        data = b'{"document":{},' + data[1:]
    pin = digest(data)
    if issue != "absent":
        (dm.ROOT.parent / "references" / (pin[7:] + ".json")).write_bytes(data)
    else:
        pin = dm.pin({"missing": True})
    monkeypatch.setattr(
        dm,
        "APPROVALS",
        {} if issue == "unapproved" else {t.build["source"]: (pin, key, collector)},
    )
    with pytest.raises(Hold):
        review(t)


def test_layers_and_cross_app(trial):
    doc = deepcopy(trial.doc)
    dm.check_layers(trial.store, doc)
    doc["docker_man"]["layers"] = dm.pin({"layers": ["sha256:" + c * 64 for c in "ba"]})
    with pytest.raises(Hold):
        dm.check_layers(trial.store, doc)
    for app in ("fastcrw-aio", "honcho-aio"):
        assert "mode" not in field.challenge(*setup(app))["docker_man"]


def test_versioned_native_is_explicit(trial, monkeypatch):
    monkeypatch.setattr(dm, "APPROVALS", {trial.build["source"]: "native"})
    doc = filled(trial.repo, trial.source, trial.build)
    assert review(trial, doc)["receipts"][dm.CPU]["manager"]["mode"] == "native"
    with pytest.raises(Hold):
        review(trial)


def test_import_observations(trial):
    form = field.challenge(trial.repo, trial.source, trial.build)
    host = trial.doc["docker_man"]
    with trial.store.open(host["config"], host["config_size"]) as f:
        config = f.read()
    data = {k: host[k] for k in ("config", "engine", "layers")}
    data["cases"] = {
        k: {name: case[name] for name in ("launches", "trace", "mutations")}
        for k, case in host["cases"].items()
    }
    raw = _canonical(data)
    result = dm.import_observations(form, raw, config)["docker_man"]
    assert result["cases"] == host["cases"]
    assert (
        result["receipt"] is result["signature"] is result["checks"]["writer"] is None
    )
    assert form["docker_man"]["layers"] is None
    for invalid in [
        b'{"engine":"wrong",' + raw[1:],
        _canonical({**data, "config": dm.pin({})}),
        _canonical({**data, "cases": {}}),
    ]:
        with pytest.raises(Hold):
            dm.import_observations(form, invalid, config)


def test_reused_supplement(trial):
    doc = deepcopy(trial.doc)
    doc["docker_man"]["supplement"]["bridge"] = doc["platforms"][dm.CPU]["workload"][
        "receipt"
    ]
    stamp(doc, trial.seal)
    with pytest.raises(Hold):
        review(trial, doc)


def test_private_packet_commands(trial, tmp_path, capsys):
    host = trial.doc["docker_man"]
    form = tmp_path / "form.json"
    form.write_bytes(_canonical(field.challenge(trial.repo, trial.source, trial.build)))
    blobs = tmp_path / "candidate/blobs/sha256"
    blobs.mkdir(parents=True)
    with trial.store.open(host["config"], host["config_size"]) as f:
        (blobs / host["config"][7:]).write_bytes(f.read())
    observations = tmp_path / "observations.json"
    observations.write_bytes(
        _canonical(
            dict(
                config=host["config"],
                engine=host["engine"],
                layers=host["layers"],
                cases={
                    k: {n: case[n] for n in ("trace", "launches", "mutations")}
                    for k, case in host["cases"].items()
                },
            )
        )
    )
    output = tmp_path / "partial.json"
    dm.main([str(form), str(output), "--observations", str(observations)])
    assert b'"signature":null' in output.read_bytes()
    with pytest.raises(FileExistsError):
        dm.main([str(form), str(output), "--observations", str(observations)])
    report = deepcopy(trial.doc)
    report["docker_man"].update(signature=None, receipt=None)
    output.write_bytes(_canonical(report))
    payload = tmp_path / "payload"
    dm.main([str(output), str(payload), "--payload"])
    assert payload.read_bytes() == _canonical(dm.aggregate(trial.doc))
    assert host["receipt"] in capsys.readouterr().out
