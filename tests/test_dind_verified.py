"""A DinD-only release still needs a new build, complete evidence and two reviews."""

import json
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_field_evidence import NOW, filled, generate, setup

from aio_fleet import dind_policy as policy
from aio_fleet import docker_manager as dm
from aio_fleet import field_evidence as field
from aio_fleet import previous_image, production_publish
from aio_fleet.evidence_store import EvidenceStore, _canonical
from aio_fleet.promotion import Hold

RULE = policy.RULES[policy.SOURCE]
CPU = policy.CPU


def sign(doc, signer, namespace=policy.DOMAIN):
    payload = dm.aggregate(doc)
    host = doc["docker_man"]
    host["receipt"] = dm.pin(payload)
    host["signature"] = signer(payload, namespace)["signature"]


def reviewed(t, doc):
    return production_publish.reviewed_state(
        t.repo, t.source, t.build, doc, recovering=False
    )


@pytest.fixture(scope="module")
def verified(tmp_path_factory):
    folder = tmp_path_factory.mktemp("dind")
    public, signer = generate(tmp_path_factory.mktemp("synthetic-verifier"))
    repo, source, build = setup("gbrain-aio")
    native = filled(repo, source, build)
    source = json.loads(
        json.dumps(source)
        .replace(build["source"], policy.SOURCE)
        .replace(build["version"], RULE.version)
    )
    run = RULE.excluded_run + 1
    build.update(
        source=policy.SOURCE,
        version=RULE.version,
        reservation=RULE.reservation,
        build_run=str(run),
    )
    build["identity"].update(id=run, attempt=1, fleet="2" * 40)
    store = EvidenceStore(folder / "store")
    layers = ["sha256:" + "b" * 64]
    raw = _canonical({"rootfs": {"diff_ids": layers}})
    config, _size = store.receipt(json.loads(raw))
    build["facts"] = {CPU: {"config": config, "subject": build["platforms"][CPU]}}
    rule = replace(RULE, origin=dm.pin(source))
    enrollment = (
        public,
        (NOW - timedelta(days=1)).isoformat(),
        (NOW + timedelta(days=3)).isoformat(),
    )
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(policy, "RULES", {policy.SOURCE: rule})
        patch.setattr(policy, "VERIFIERS", {policy.SOURCE: enrollment})
        patch.setattr(production_publish, "current_time", lambda: NOW)
        form = field.challenge(repo, source, build)
        assert (
            form["docker_man"]["mode"] == policy.MODE
            and "unraid" not in form["docker_man"]
        )
        assert form["docker_man"]["schema"] == 3
        expected = json.loads(Path(rule.traces).read_bytes())
        start = int(NOW.timestamp()) - 1000
        tick = start + 1
        cases = {}
        for key, case in form["docker_man"]["cases"].items():
            launches = {}
            for phase in case["launches"]:
                launches[phase] = {
                    "id": dm.pin({"key": key, "phase": phase}),
                    "ready": 4,
                    "stop": 3,
                    "peak": 101000,
                    "start": tick,
                    "end": tick + 10,
                }
                tick += 11
            cases[key] = {"launches": launches, "mutations": 8, "trace": expected[key]}
        observation = {
            "layers": dm.pin({"layers": layers}),
            "config": config,
            "engine": rule.engine,
            "cases": cases,
        }
        partial = dm.import_observations(form, _canonical(observation), raw)
        for seq, phase in enumerate(("matrix", "supplement"), 1):
            (folder / (phase + ".json")).write_bytes(
                _canonical(
                    {
                        "run": run + seq,
                        "attempt": 1,
                        "controller": build["identity"]["fleet"],
                        "build": dm.pin(build),
                    }
                )
            )
            offset = start + (seq - 1) * 500
            (folder / (phase + ".telemetry")).write_text(
                "".join(
                    f"{t} 4000000 3000000 1024\n" for t in range(offset, offset + 470)
                )
            )
        tests = {
            "bridge": {
                "port": 43100,
                "anonymous": 401,
                "conflict": True,
                "reads": 18,
                "tls": True,
                "scoped": True,
                "overlap": 6,
                "ready_ms": [33010, 9122, 9102],
            },
            "custom_owner": {
                "uid": 1317,
                "gid": 1428,
                "service_uid": 99,
                "service_gid": 100,
                "read_only": True,
                "retained": True,
                "edited": True,
                "denied": True,
                "quiescent": True,
                "automation_off": True,
                "verified_mounts": True,
            },
            "transaction": {
                "active": True,
                "committed": True,
                "pending": False,
                "clean": True,
                "control": True,
                "restarted": True,
                "recreated": True,
                "stop_ms": [3234, 3000, 3004],
            },
        }
        for k, result in tests.items():
            result.update(
                test=k,
                session_hash="7" * 64,
                image=config,
                build=dm.pin(build),
                run=run + 2,
            )
            (folder / (k + ".json")).write_bytes(_canonical(result))
        doc = policy.import_records(partial, folder)
        doc["platforms"] = native["platforms"]
        p = doc["platforms"][CPU]
        for i, part in enumerate(
            [p["workload"], p["stateful"], *p["upgrades"].values()]
        ):
            part["receipt"] = dm.pin({"part": i})
        doc["measured_at"] = NOW.isoformat()
        host = doc["docker_man"]
        host["checks"] = dict.fromkeys(host["checks"], "passed")
        for k in ("models", "restoration"):
            host[k] = dict.fromkeys(host[k], "passed")
            host[k]["receipt"] = dm.pin({"proof": k})
        sign(doc, signer)
        yield SimpleNamespace(
            doc=doc,
            signer=signer,
            repo=repo,
            source=source,
            build=build,
            store=store,
            partial=partial,
            folder=folder,
            rule=rule,
            enrollment=enrollment,
        )


def test_source_only_transition_and_replay(verified):
    t = verified
    policy.preflight(t.repo, t.source, RULE.reservation, RULE.ledger, NOW)
    assert len(_canonical(t.doc)) <= 48000
    state = reviewed(t, t.doc)
    assert state["receipts"][CPU]["manager"]["mode"] == "dind_verified"
    assert dm.aggregate(t.doc)["purpose"] == policy.DOMAIN
    proof = {
        **t.build,
        "approved_source": t.source,
        "attestation": {"document": t.doc},
        "measured_at": t.doc["measured_at"],
    }
    env = {k: t.build[k] for k in ("repo", "index", "build_run", "reservation")}
    env["qualification"] = state
    previous_image._manager_replay(t.store, env, proof)
    state["receipts"][CPU]["manager"]["mode"] = "native"
    with pytest.raises(Hold):
        previous_image._manager_replay(t.store, env, proof)
    with pytest.raises(Hold):
        field.measurements(
            t.repo, t.source, t.build, t.doc, NOW, {"attestor": "unreviewed"}
        )


@pytest.mark.parametrize(
    "fault",
    [
        "absent",
        "invalid",
        "expired",
        "premature",
        "too_long",
        "ledger",
        "origin",
        "reservation",
        "source",
        "version",
    ],
)
def test_build_admission(verified, monkeypatch, fault):
    t = verified
    key, start, end = t.enrollment
    source = deepcopy(t.source)
    ledger = RULE.ledger
    reservation = RULE.reservation
    if fault == "absent":
        monkeypatch.setattr(policy, "VERIFIERS", {})
    elif fault == "invalid":
        key = "invalid"
    elif fault == "expired":
        end = NOW.isoformat()
    elif fault == "premature":
        start = (NOW + timedelta(hours=2)).isoformat()
    elif fault == "too_long":
        end = (NOW + timedelta(days=90)).isoformat()
    elif fault == "ledger":
        ledger = "c" * 40
    elif fault == "origin":
        source["history"].clear()
    elif fault == "reservation":
        reservation = "0" * 64
    elif fault == "source":
        source["state"]["main_sha"] = "d" * 40
    elif fault == "version":
        source["state"]["version"] = "v1.0.0-aio.1"
    if fault != "absent":
        monkeypatch.setattr(policy, "VERIFIERS", {policy.SOURCE: (key, start, end)})
    with pytest.raises(Hold):
        policy.preflight(t.repo, source, reservation, ledger, NOW)


@pytest.mark.parametrize(
    "fault",
    [
        "prior_run",
        "prior_controller",
        "attempt",
        "subject",
        "config",
        "controller",
        "origin",
        "reservation",
        "other_source",
        "profile",
        "traces",
        "conflict",
        "not_enrolled",
    ],
)
def test_no_legacy_fallback(verified, monkeypatch, fault):
    t = verified
    build = deepcopy(t.build)
    source = deepcopy(t.source)
    issuer = build["identity"]
    if fault == "prior_run":
        issuer["id"] = RULE.excluded_run
        build["build_run"] = str(RULE.excluded_run)
    elif fault == "prior_controller":
        issuer["fleet"] = RULE.excluded_controller
    elif fault == "attempt":
        issuer["attempt"] = True
    elif fault == "subject":
        build["facts"][CPU]["subject"] = dm.pin({})
    elif fault == "config":
        build["facts"][CPU]["config"] = None
    elif fault == "controller":
        issuer["fleet"] = "untrusted"
    elif fault == "origin":
        source["previous"]["ghcr"] = dm.pin({})
    elif fault == "reservation":
        build["reservation"] = "b" * 64
    elif fault == "other_source":
        with pytest.raises(Hold):
            dm.selection({**build, "source": "d" * 40})
        return
    elif fault == "profile":
        monkeypatch.setattr(
            policy, "RULES", {policy.SOURCE: replace(t.rule, harness=dm.pin({}))}
        )
    elif fault == "traces":
        monkeypatch.setattr(
            policy, "RULES", {policy.SOURCE: replace(t.rule, reference=dm.pin({}))}
        )
    elif fault == "conflict":
        monkeypatch.setattr(dm, "APPROVALS", {policy.SOURCE: "native"})
    elif fault == "not_enrolled":
        monkeypatch.setattr(policy, "VERIFIERS", {})
    with pytest.raises(Hold):
        field.challenge(t.repo, source, build)


@pytest.mark.parametrize(
    "fault",
    [
        "mode",
        "schema",
        "controller",
        "reference",
        "transition",
        "verifier",
        "signature",
        "namespace",
        "unsigned",
        "layers",
        "reuse",
        "stateful",
        "workload",
        "recovery",
        "auth",
        "live",
        "integrity",
        "stale",
        "monitor",
        "duplicate",
        "case",
        "trace",
        "mutation",
        "id",
        "cutoff",
        "interval",
        "run",
        "attempt",
        "binding",
        "duration",
        "old_supplement",
        "failure",
        "collision",
        "session",
        "pending",
        "owner",
        "timeouts",
        "restarts",
        "extra",
        "wrong_tag",
    ],
)
def test_denies_even_resigned_drift(verified, fault):
    t = verified
    doc = deepcopy(t.doc)
    host = doc["docker_man"]
    platform = doc["platforms"][CPU]
    first = host["cases"]["00"]
    launch = first["launches"]["fresh"]
    supp = host["observed"]["supplement"]
    results = host["results"]
    if fault in ("mode", "schema", "controller", "reference", "transition", "verifier"):
        host[fault] = "native"
    elif fault == "layers":
        host["layers"] = "bad"
    elif fault == "reuse":
        host["models"]["receipt"] = platform["workload"]["receipt"]
    elif fault == "stateful":
        platform["stateful"]["interrupted_migration"] = None
    elif fault == "workload":
        platform["workload"]["concurrency"] = 1
    elif fault == "recovery":
        next(iter(platform["upgrades"].values()))["rollback"] = "pending"
    elif fault == "auth":
        host["checks"]["mcp"] = "pending"
    elif fault == "live":
        host["models"]["live"] = "fixture"
    elif fault == "integrity":
        host["restoration"]["integrity"] = None
    elif fault == "stale":
        doc["measured_at"] = (NOW - timedelta(days=4)).isoformat()
    elif fault == "monitor":
        supp["max_gap"] = 6
    elif fault == "duplicate":
        host["monitor"]["supplement"] = host["monitor"]["matrix"]
    elif fault == "case":
        del host["cases"]["03"]
    elif fault == "trace":
        first["trace"]["engine"] = dm.pin({})
    elif fault == "mutation":
        first["mutations"] = 7
    elif fault == "id":
        launch["id"] = first["launches"]["verify"]["id"]
    elif fault == "cutoff":
        host["observed"]["matrix"]["start"] = launch["start"] + 1
    elif fault == "interval":
        supp["end"] = supp["start"] + 2
    elif fault == "run":
        supp["run"] = host["observed"]["matrix"]["run"]
    elif fault == "attempt":
        supp["attempt"] = True
    elif fault == "binding":
        supp["build"] = dm.pin({})
    elif fault == "duration":
        results["bridge"]["ready_ms"] = [1, 2, 130001]
    elif fault == "old_supplement":
        del results["bridge"]["build"]
    elif fault == "failure":
        results["transaction"]["control"] = False
    elif fault == "collision":
        results["bridge"]["conflict"] = 1
    elif fault == "session":
        results["bridge"]["session_hash"] = "f" * 64
    elif fault == "pending":
        results["transaction"]["pending"] = True
    elif fault == "owner":
        results["custom_owner"]["uid"] = 99
    elif fault == "timeouts":
        results["transaction"]["stop_ms"] = [1, 2, 90000]
    elif fault == "restarts":
        results["transaction"]["recreated"] = False
    elif fault == "extra":
        results["bridge"]["unknown"] = True
    elif fault == "wrong_tag":
        results["transaction"]["image"] = dm.pin({})
    for k, row in results.items():
        host["supplement"][k] = dm.pin(row)
    sign(doc, t.signer, dm.REPLAY if fault == "namespace" else policy.DOMAIN)
    if fault == "signature":
        host["signature"] = "invalid"
    if fault == "unsigned":
        host["signature"] = None
    with pytest.raises(Hold):
        reviewed(t, doc)


def test_no_shadow_import(verified, tmp_path):
    for p in verified.folder.glob("*.json"):
        (tmp_path / p.name).write_bytes(p.read_bytes())
    for p in verified.folder.glob("*.telemetry"):
        (tmp_path / p.name).write_bytes(p.read_bytes())
    (tmp_path / "matrix.telemetry").write_text("1 1 1 1\n" * 20)
    with pytest.raises(Hold):
        policy.import_records(verified.partial, tmp_path)
    with pytest.raises(Hold):
        policy.import_records(verified.doc, verified.folder)
