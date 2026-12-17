"""Real Git remotes, an owner-reviewed miniature OCI graph and separate service maps."""

import os
import shutil
import subprocess
from copy import copy, deepcopy
from types import SimpleNamespace

import pytest
import test_field_evidence as fields
import test_release_chain as snapshots
from test_release_gate import settings
from test_release_owner import remote
from test_sealed_transfer import APP, build

from aio_fleet import production_publish as publish
from aio_fleet import registry_transport as transport
from aio_fleet import release_controller as control
from aio_fleet import release_dispatch as dispatch
from aio_fleet import release_rollback as rollback
from aio_fleet.evidence_store import EvidenceStore
from aio_fleet.journal import git, transaction
from aio_fleet.promotion import Hold, immutable_tags
from aio_fleet.release_ledger import Ledger
from aio_fleet.release_owner import own

FLEET = "d" * 40


def fixture(tmp_path, monkeypatch):
    repo, entry, _ = snapshots.sample()
    store = EvidenceStore(tmp_path / "staging")
    _, _, _, _, index, size, platforms = build(store)
    blobs = [
        ("sha256:" + p.name, p.stat().st_size)
        for p in (store.root / "objects").iterdir()
    ]
    old = build(EvidenceStore(tmp_path / "previous"), "old")
    for obj in (old[0].root / "objects").iterdir():
        pin = ("sha256:" + obj.name, obj.stat().st_size)
        with old[0].open(*pin) as stream:
            store.ingest(stream, *pin)
        blobs.append(pin)
    _, base, proof = fields.setup(APP)
    state = base.pop("state")
    state["source_pr"]["number"] = 1
    state["release_pr"]["number"] = 2
    versions = entry["plan"]["previous"]
    first = versions[0]
    initial = {
        "app": APP,
        "closed": "2026-12-11",
        "floor": first,
        "versions": versions,
        "previous": dict.fromkeys(("ghcr", "dockerhub"), old[4]),
        "indexes": {first: old[4], "latest": old[4], versions[1]: fields.DIGEST},
        "history": {
            first: old[-1],
            versions[1]: dict.fromkeys(platforms, fields.DIGEST),
        },
    }
    config = settings()
    config["channels"][APP]["activation"] = transaction(initial)
    subprocess.run(["git", "init", "--bare", str(tmp_path / "remote")], check=True)
    checkout = tmp_path / "working"
    checkout.mkdir()
    (checkout / "tests/fixtures").mkdir(parents=True)
    shutil.copy("tests/fixtures/catalog-history.yml", checkout / "tests/fixtures")
    monkeypatch.chdir(checkout)
    git("init")
    git("remote", "add", "origin", str(tmp_path / "remote"))
    ledger = Ledger(repo)
    ledger.seed(first, initial["closed"], initial=initial)
    baseline = {**initial, "base": snapshots.BASE}
    source = {**baseline, "state": state}
    with own(ledger, run=11, attempt=1, fleet=FLEET, authorized=lambda: True) as owner:
        key = owner.reserve(entry, state["version"], origin=baseline)
        owner.bind(key, "source", source)
    proof.update(
        index=index,
        platforms=platforms,
        size=size,
        reservation=key,
        artifacts={"native": list(store.receipt({"source": "fixture"}))},
    )
    proof["identity"]["fleet"] = FLEET
    report = fields.filled(repo, source, proof)

    def inspect(target, app, origin, reservation, run, fleet):
        assert (app, origin, reservation, run, fleet) == (repo, source, key, 42, FLEET)
        for pair in [*blobs, *proof["artifacts"].values()]:
            with store.open(*pair) as stream:
                target.ingest(stream, *pair)
        return proof, blobs

    monkeypatch.setattr(publish.field, "inspect_run", inspect)
    monkeypatch.setattr(
        publish.field, "observe", lambda *a: deepcopy(proof["identity"])
    )
    monkeypatch.setattr(publish.previous_image, "endpoints", lambda *a: ())
    monkeypatch.setattr(publish.previous_image, "capture", lambda *a, **k: ([], None))
    monkeypatch.setattr(publish, "current_time", lambda: fields.NOW)
    restored = EvidenceStore(tmp_path / "recovered")
    row = publish.receipt(restored, ledger, config, FLEET, key, report)
    verified = publish.verify_local(
        restored, repo, key, source, config, row, report, recovering=False
    )
    assert verified["index"] == index and verified["state"]["candidate"] == platforms
    return SimpleNamespace(
        repo=repo,
        key=key,
        config=config,
        source=source,
        row=row,
        report=report,
        store=restored,
        old=old,
        index=index,
        state=verified["state"],
        ledger=ledger,
        entry=entry,
    )


def setup_authority(monkeypatch, f):
    monkeypatch.setattr(
        control.chain,
        "tip",
        lambda repo: (
            FLEET if repo == control.REPOSITORY else f.source["state"]["main_sha"]
        ),
    )
    monkeypatch.setattr(
        control, "gate", lambda *args, **kwargs: (f.config, FLEET, f.run)
    )
    monkeypatch.setattr(control.chain, "refresh", lambda repo, entry: None)
    monkeypatch.setattr(control.chain, "collect", lambda *args: f.source["state"])
    monkeypatch.setattr(control.origin, "validate", lambda *args: None)
    monkeypatch.setattr(control, "http_json", lambda url: remote(id=41, head_sha=FLEET))
    monkeypatch.setattr(publish, "grants", lambda repo: SimpleNamespace(app=repo.name))
    f.run = 41


def test_interruption_preserves_single_approved_build(tmp_path, monkeypatch):
    f = fixture(tmp_path, monkeypatch)
    setup_authority(monkeypatch, f)
    request = dispatch.Request(APP, "promote", f.key, "", None, None, f.report)
    expected = dispatch.preflight(f.ledger, f.config, FLEET, request)
    assert expected == transaction(f.row)
    with pytest.raises(Hold, match="receipt changed"):
        publish.match_approval(f.row, "0" * 64)

    def publish_now(ledger, recover=""):
        return publish.publish(
            ledger, f.config, FLEET, f.run, f.key, f.report, recover, expected, f.store
        )

    endpoints = {}
    writes = []
    network = os.getenv("AIO_LOOPBACK_REGISTRIES") == "1"
    if network:
        # Map both approved destinations to separate, disposable registries.
        # Never grant them a token, even in the CI runner.
        monkeypatch.setattr(transport, "LOCAL", ("127.0.0.1:5121", "127.0.0.1:5122"))
        with publish.transfer.recover(*f.old) as (layout, _, _):
            for host in transport.LOCAL:
                subprocess.run(
                    [
                        "skopeo",
                        "copy",
                        "--all",
                        "--preserve-digests",
                        "--dest-tls-verify=false",
                        "oci:" + str(layout) + ":sealed",
                        "docker://" + host + "/factory/approved:latest",
                    ],
                    check=True,
                )
        for host, local in zip(transport.HOSTS, transport.LOCAL, strict=True):
            endpoints[host] = transport.Endpoint(
                local, "factory/approved", None, lambda: True
            )
            endpoints[host].put_manifest(
                f.source["floor"], endpoints[host].read("latest"), transport.INDEX
            )
    else:
        with f.old[0].open(f.old[4], f.old[5]) as stream:
            raw = stream.read()

        class Memory:
            def __init__(self):
                self.objects = {
                    "latest": raw,
                    f.source["floor"]: raw,
                    **{
                        "sha256:" + p.name: p.read_bytes()
                        for p in (f.old[0].root / "objects").iterdir()
                    },
                }

            def read(self, tag):
                return self.objects.get(tag)

            def put_blob(self, path):
                self.objects[path.name] = path.read_bytes()

            def verify_blob(self, path):
                assert self.objects[path.name] == path.read_bytes()

            def verify_object(self, key, size):
                assert (
                    len(self.objects[key]) == size
                    and transport.digest(self.objects[key]) == key
                )

            def put_manifest(self, tag, body, media):
                self.objects[tag] = self.objects[transport.digest(body)] = body

        endpoints = {host: Memory() for host in transport.HOSTS}

    def endpoint(host, path, grants, guard):
        assert grants.app == APP
        assert path == ("dub19/" if host == transport.HOSTS[0] else "wgross19/") + APP
        # Each anonymous and authenticated client owns its guard. They share
        # only the backing registry (or the in-memory object map).
        target = copy(endpoints[host])
        target.guard = guard

        def put(tag, body, media):
            assert target.guard() and guard()
            target.put_manifest(tag, body, media)
            if media == transport.INDEX:
                writes.append((host, tag))
                if len(writes) in (7, 9):
                    raise TimeoutError

        return SimpleNamespace(
            read=target.read,
            put_blob=target.put_blob,
            verify_blob=target.verify_blob,
            verify_object=target.verify_object,
            put_manifest=put,
        )

    monkeypatch.setattr(transport, "Endpoint", endpoint)
    with pytest.raises(TimeoutError):
        publish_now(f.ledger)
    fresh = Ledger(f.repo)
    assert len(fresh.data["active"]["verified"]) == 6
    assert fresh.data["writer"]["run"] == 41
    assert fresh.data["active"]["records"]["evidence"] == f.row
    assert transport.digest(endpoints[transport.HOSTS[1]].read("latest")) == f.old[4]

    f.run = 43
    with pytest.raises(Hold):
        publish.receipt(
            f.store, fresh, f.config, FLEET, f.key, {**f.report, "build_run": "43"}
        )
    with monkeypatch.context() as patch:
        patch.setattr(publish.field, "observe", lambda *a: {})
        with pytest.raises(Hold, match="expired"):
            publish_now(fresh, fresh.head)
        assert len(writes) == 7
    with pytest.raises(Hold, match="occupied"):
        publish_now(fresh)
    assert f.index in publish_now(fresh, fresh.head)
    f.run = 44
    assert f.index in publish_now(Ledger(f.repo))
    final = Ledger(f.repo).data
    assert not final["writer"] and len(final["active"]["verified"]) == 8
    assert final["active"]["records"]["distribution"]["index"] == f.index
    assert writes == [
        (host, tag)
        for tag in (*immutable_tags(f.state), "latest")
        for host in transport.HOSTS
    ]
    assert (
        final["floor"] == f.source["floor"]
        and "smoke" not in final["active"]["records"]
    )

    # A failed public smoke can restore only the pinned previous image.
    monkeypatch.setattr(
        rollback.listing, "prior_releases", lambda _repo: f.source["versions"]
    )
    monkeypatch.setattr(rollback.listing, "reader", lambda *a, **k: None)
    monkeypatch.setattr(control, "http_json", lambda url: remote(id=45, head_sha=FLEET))

    def withdraw(recovery=""):
        ledger = Ledger(f.repo)
        req = dispatch.Request(
            APP, "rollback", f.key, recovery, None, None, None, previous=f.old[4]
        )
        approved = dispatch.preflight(ledger, f.config, FLEET, req)
        return rollback.execute(
            ledger, f.config, FLEET, f.run, f.key, f.old[4], recovery, approved
        )

    f.run = 45
    with pytest.raises(TimeoutError):
        withdraw()
    partial = Ledger(f.repo)
    records = partial.data["active"]["records"]
    assert records["rollback"]["previous"] == f.old[4] and "restored" not in records
    assert partial.data["writer"]["run"] == 45
    assert [transport.digest(c.read("latest")) for c in endpoints.values()] == [
        f.old[4],
        f.index,
    ]
    with pytest.raises(Hold):
        publish_now(partial, partial.head)
    with pytest.raises(Hold):
        dispatch.public.subject(partial, f.config, f.key)
    f.run = 46
    with pytest.raises(Hold):
        withdraw()
    assert "quarantined" in withdraw(partial.head)
    f.run = 47
    assert "quarantined" in withdraw()
    settled = Ledger(f.repo)
    assert settled.data["writer"] is None
    assert (
        settled.data["active"]["id"] == f.key
        and settled.data["floor"] == final["floor"]
    )
    assert settled.data["closed"] == final["closed"]
    assert settled.data["active"]["records"]["restored"] == dict.fromkeys(
        ("ghcr", "dockerhub"), f.old[4]
    )
    assert writes[8:] == [(host, "latest") for host in transport.HOSTS]
    for target in endpoints.values():
        assert transport.digest(target.read("latest")) == f.old[4]
        for tag in immutable_tags(f.state):
            assert transport.digest(target.read(tag)) == f.index
    with own(settled, run=48, attempt=1, fleet=FLEET, authorized=lambda: True) as owner:
        assert not owner.approves(APP, f.key, tuple(f.row["envelope"]))
        with pytest.raises(Hold):
            owner.bind(f.key, "smoke", {"passed": True})
        with pytest.raises(Hold):
            settled.close(f.key, f.state)


def test_ledger_and_pins_cannot_be_swapped(tmp_path, monkeypatch):
    f = fixture(tmp_path, monkeypatch)
    setup_authority(monkeypatch, f)
    assert publish.refresh(f.ledger, f.config, f.key) == f.source
    for field, value in [
        ("objects", 500),
        ("source", "0" * 64),
        ("app", "honcho-aio"),
        ("build", 9),
        ("fleet", "8" * 40),
        ("proof", f.row["envelope"]),
        ("policy", "a" * 64),
    ]:
        with pytest.raises(Hold):
            publish.verify_local(
                f.store,
                f.repo,
                f.key,
                f.source,
                f.config,
                {**f.row, field: value},
                f.report,
                recovering=False,
            )
    monkeypatch.setattr(
        control.chain,
        "collect",
        lambda *a: {**f.source["state"], "release_notes": False},
    )
    with pytest.raises(Hold, match="checks or catalog"):
        publish.refresh(f.ledger, f.config, f.key)
    f.ledger.data["active"]["origin"]["base"] = "e" * 40
    with pytest.raises(Hold, match="reservation"):
        publish.source_record(f.ledger, f.config, f.key)


def test_promote_dispatch_rechecks_report_before_ledger_access(tmp_path, monkeypatch):
    import json
    from contextlib import nullcontext

    f = fixture(tmp_path, monkeypatch)
    setup_authority(monkeypatch, f)
    for k, value in {
        "APP": APP,
        "OPERATION": "promote",
        "RESERVATION": f.key,
        "RECOVERY_HEAD": "",
        "QUALIFICATION": json.dumps(f.report),
        "GITHUB_OUTPUT": str(tmp_path / "result"),
        "RUNNER_TEMP": str(tmp_path),
        **dict.fromkeys(dispatch.PR_IDS, ""),
    }.items():
        monkeypatch.setenv(k, value)
    monkeypatch.setattr(
        dispatch, "load_manifest", lambda *_: SimpleNamespace(repo=lambda _: f.repo)
    )
    monkeypatch.setattr(dispatch, "drained", lambda *_: None)
    gates = []

    def gate(app, workflow, purpose, *, approved):
        gates.append((purpose, approved))
        return f.config, FLEET, f.run

    monkeypatch.setattr(dispatch.guard, "gate", gate)
    monkeypatch.setattr(
        dispatch.api, "ledger_access", lambda *_: pytest.fail("premature ledger access")
    )
    dispatch.main("preflight")
    plan = dict(
        line.split("=") for line in (tmp_path / "result").read_text().splitlines()
    )
    assert plan == {"head": f.ledger.head, "pin": transaction(f.row)}
    monkeypatch.setenv("REVIEWED_HEAD", plan["head"])
    monkeypatch.setenv("REVIEWED_PIN", plan["pin"])
    dispatch.main("stage")
    assert gates == [("read", False), ("read", True)]
    monkeypatch.setattr(dispatch.api, "ledger_access", lambda *_: nullcontext())
    monkeypatch.setattr(
        publish, "grants", lambda *_: pytest.fail("unreviewed transfer")
    )
    changed = deepcopy(f.report)
    changed["docker_man"]["receipt"] = "sha256:" + "8" * 64
    monkeypatch.setenv("QUALIFICATION", json.dumps(changed))
    with pytest.raises(Hold, match="Staged content"):
        dispatch.main("transfer")
    assert Ledger(f.repo).head == f.ledger.head
