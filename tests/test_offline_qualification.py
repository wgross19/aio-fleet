"""The recovery operator has neither GitHub nor registry access or signing authority."""

import io
import json
import tarfile
import zipfile
from pathlib import Path

import pytest
import test_field_evidence as fields
from test_hosted_receipts import SHA, actions
from test_locked_archive import APP, KEY, PLATFORM
from test_release_build import metrics
from test_sealed_transfer import build

from aio_fleet import field_evidence as field
from aio_fleet import hosted_receipts as hosted
from aio_fleet import qualification_packet as packet
from aio_fleet.archive_audit import check_graph
from aio_fleet.evidence_store import EvidenceStore, _canonical
from aio_fleet.promotion import Hold
from aio_fleet.qualified_transfer import digest
from aio_fleet.sealed_transfer import recover


def archive(entries):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as z:
        for name, value in entries.items():
            z.writestr(name, value)
    return output.getvalue()


def signed_bundle(tmp_path):
    repo, source, _ = fields.setup(APP)
    public, sign = fields.generate(tmp_path)
    store = EvidenceStore(tmp_path / "retained")
    state = source["state"]
    version = state["version"]
    sha = state["main_sha"]
    labels = {
        "org.opencontainers.image.revision": sha,
        "org.opencontainers.image.version": version,
    }
    native = build(EvidenceStore(tmp_path / "native"), labels=labels)
    with recover(*native) as (layout, index, count):
        result = io.BytesIO()
        with tarfile.open(fileobj=result, mode="w") as tar:
            for f in sorted(layout.rglob("*")):
                if f.is_file():
                    tar.add(f, arcname=f.relative_to(layout), recursive=False)
    data = result.getvalue()
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        facts, objects = check_graph(
            tar, digest(index), APP, "amd64", "42", expected=sha
        )
    assert count == objects
    sha256 = digest(data)[7:]
    facts.update(archive_sha256=sha256, attempt="1", fleet_revision=SHA)
    report = {
        "reservation": KEY,
        "version": version,
        "facts": facts,
        "workload": metrics(APP, facts["config"]),
    }
    raw = {
        "candidate": archive(
            {"index": digest(index), "checksum": sha256, "image.tar": data}
        ),
        "observation": archive({"native.json": _canonical(report)}),
    }
    jobs, names, result = actions()
    obs = hosted.observe(42, hosted.WORKFLOW, SHA, jobs, names, result.__getitem__)
    for name, row in obs["artifacts"].items():
        body = raw[name.split("-")[0]]
        row.update(digest=digest(body), size=len(body))
        store.ingest(io.BytesIO(body), digest(body), len(body))
    release = {"source": sha, "version": version, "reservation": KEY}
    proof, pins = hosted.collect(store, repo, release, 42, obs)
    _, _, _, _, previous, _, history = build(store, "old")
    source["previous"] = dict.fromkeys(("dockerhub", "ghcr"), previous)
    source["history"]["v1.1.1-aio.1"] = history
    source["indexes"] = {
        "latest": previous,
        "v1.1.1-aio.1": previous,
        "v1.1.0-aio.1": "sha256:" + "8" * 64,
    }
    claim = sign(fields.filled(repo, source, proof))
    env, record, _ = field.seal(
        store, repo, source, proof, pins, claim, public, fields.NOW
    )
    objects = [
        ("sha256:" + p.name, p.stat().st_size)
        for p in (store.root / "objects").iterdir()
    ]
    return (store, repo, KEY, env, record, objects), public


def document(store, pin):
    with store.open(*pin) as f:
        return json.load(f)


@pytest.mark.parametrize(
    "fault",
    [
        "key",
        "signature",
        "source",
        "observation",
        "zip",
        "metrics",
        "fake_replay",
        None,
    ],
)
def test_repeat_native_checks_offline(tmp_path, monkeypatch, fault):
    (store, repo, _, env, record, _), key = signed_bundle(tmp_path)
    proof = document(store, record)
    approved = document(store, env)
    monkeypatch.setattr(
        hosted, "response", lambda *a, **k: pytest.fail("network access")
    )
    if fault == "key":
        key, _ = fields.generate(tmp_path / "native")
    if fault == "signature":
        proof["attestation"]["signature"] = "invalid"
    if fault == "source":
        proof["approved_source"]["unauthorized"] = True
    if fault == "metrics":
        proof["measurements"][PLATFORM][0]["cpus"] += 1
    if fault in ("zip", "observation"):
        prefix = "candidate" if fault == "zip" else fault
        (pin,) = [
            pin for name, pin in proof["artifacts"].items() if name.startswith(prefix)
        ]
        (store.root / "objects" / pin[0][7:]).unlink()
    if fault == "fake_replay":
        monkeypatch.setattr(field, "replay_native", lambda *a: ({"fake": True}, []))
    if fault:
        with pytest.raises((Hold, OSError)):
            field.verify_retained(store, repo, approved, proof, key)
        return
    result = field.verify_retained(store, repo, approved, proof, key)
    assert result == {
        "attestor": field.check_key(key),
        "source": "a" * 40,
        "build": "42",
        "objects": 8,
        "artifacts": 2,
    }
    out = tmp_path / "candidate"
    assert packet.materialize(store, repo, field.retained_build(proof), out) == 8
    (root,) = json.loads((out / "index.json").read_bytes())["manifests"]
    assert root["digest"] == approved["index"]
    with pytest.raises(Hold):
        packet.materialize(store, repo, field.retained_build(proof), out)


@pytest.mark.parametrize(
    "fault",
    [
        "unexpected",
        "missing",
        "wrong_app",
        "attempt",
        "wrong_run",
        "substitute",
        "size",
    ],
)
def test_archive_identity_is_exact(tmp_path, fault):
    (store, repo, _, _, pin, _), _ = signed_bundle(tmp_path)
    build_doc = field.retained_build(document(store, pin))
    issuer = build_doc["identity"]
    if fault == "unexpected":
        issuer["jobs"]["other"] = 234
    if fault == "missing":
        issuer["artifacts"].popitem()
    if fault == "wrong_app":
        build_doc["repo"] = "another/repo"
    if fault == "attempt":
        issuer["attempt"] = 2
    if fault == "wrong_run":
        build_doc["build_run"] = "43"
    if fault == "substitute":
        next(iter(issuer["artifacts"].values()))["digest"] = digest(b"other")
    if fault == "size":
        next(iter(issuer["artifacts"].values()))["size"] = 0
    with pytest.raises(Hold):
        hosted.replay_native(store, repo, build_doc)


@pytest.mark.parametrize("changed", ["main", "ledger", "late", None])
def test_operator_packet_delivery_only_if_current(tmp_path, monkeypatch, changed):
    (store, repo, key, _, pin, _), _ = signed_bundle(tmp_path)
    proof = document(store, pin)
    build_doc = field.retained_build(proof)
    source = proof["approved_source"]

    class Ledger:
        def __init__(self, _repo):
            self.data = {"active": {"records": {"source": source}}}

    class Manifest:
        def repo(self, name):
            assert name == repo.name
            return repo

    observed = [SHA, "0" * 40 if changed == "main" else SHA, SHA]
    status = [
        source["state"],
        {} if changed == "ledger" else source["state"],
        {} if changed == "late" else source["state"],
    ]
    monkeypatch.setattr(packet, "Ledger", Ledger)
    monkeypatch.setattr(packet, "tip", lambda *_: observed.pop(0))
    monkeypatch.setattr(packet, "stable", lambda *_: status.pop(0))
    monkeypatch.setattr(packet, "inspect_run", lambda *_: (build_doc, []))

    def export():
        return packet.packet(store, Manifest(), repo.name, 42, key)

    layout = tmp_path / "candidate"
    if changed is not None:
        with pytest.raises(Hold, match="changed"):
            export()
        assert not layout.exists()
    else:
        form = export()
        assert not form["measured_at"] and not form["docker_man"]["current"]
        assert form["index"] == build_doc["index"] and (layout / "index.json").is_file()
        assert all(
            check["rollback"] is None
            for check in form["platforms"][PLATFORM]["upgrades"].values()
        )


@pytest.mark.parametrize("app", packet.APPS)
def test_single_trial_is_independently_replayable(tmp_path, monkeypatch, app):
    from test_archive_audit import make_pair

    from aio_fleet import archive_audit

    # FastCRW's qualified-build trial uses a different historical pin from
    # candidate-rehearsal. Generate the synthetic archive for the former.
    revision = packet.TRIAL[app]
    monkeypatch.setitem(archive_audit.FIXTURES, app, (revision, "example:local"))
    jobs, names, records = actions(app)
    downloads = {}
    for item in records["runs/42/artifacts?per_page=100"]["artifacts"]:
        arch = item["name"].split("-")[-1]
        pair = make_pair(
            tmp_path,
            None,
            app,
            arch,
            labels={
                "org.opencontainers.image.revision": revision,
                "org.opencontainers.image.version": "trial",
            },
        )
        if item["name"].startswith("candidate-"):
            raw = pair["build"].read_bytes()
        else:
            with zipfile.ZipFile(pair["observation"]) as z:
                facts = json.loads(z.read("candidate.json"))
            raw = archive(
                {
                    "native.json": _canonical(
                        {
                            "facts": facts,
                            "reservation": "trial",
                            "version": "trial",
                            "workload": metrics(app, facts["config"]),
                        }
                    )
                }
            )
        item.update(digest=digest(raw), size_in_bytes=len(raw))
        downloads[f"artifacts/{item['id']}/zip"] = raw

    def observe(run, workflow, fleet, actual_jobs, actual_names):
        assert (actual_jobs, actual_names) == (jobs, names)
        return hosted.observe(
            run, workflow, fleet, actual_jobs, actual_names, records.__getitem__
        )

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected network or production path")

    monkeypatch.setattr(packet, "packet", forbidden)
    monkeypatch.setattr(packet, "observe", observe)
    monkeypatch.setattr(hosted, "response", lambda path: io.BytesIO(downloads[path]))
    root = tmp_path / "trial"
    args = [f"trial-{app}", "42", SHA, str(root)]
    packet.main(args)
    report = root / "trial.json"
    pin = digest(report.read_bytes())
    doc = json.loads(report.read_bytes())
    assert doc["scope"] == "trial" and list(doc["apps"]) == [app]
    assert doc["apps"][app]["source"] == revision
    assert not (root / "form.json").exists() and not (root / "candidate").exists()
    monkeypatch.setattr(packet, "observe", forbidden)
    monkeypatch.setattr(hosted, "response", forbidden)
    offline = ["--offline-digest", pin]
    packet.main(args + offline)
    bindings = root / "evidence" / "bindings"
    bindings.rmdir()  # File-only transports omit empty directories.
    packet.main(args + offline)
    assert not bindings.exists()

    # A one-app rehearsal has exactly as many jobs as a reserved build.
    # The original ZIPs must still fail the reserved observation check.
    store = EvidenceStore(root / "evidence")
    repo = packet.load_manifest(Path("fleet.yml")).repo(app)
    with pytest.raises(Hold, match="Wrong reserved native report"):
        hosted.collect(
            store,
            repo,
            {"reservation": KEY, "version": "v1.2.3-aio.1", "source": revision},
            42,
            doc["identity"],
        )

    for change in (
        [app, *args[1:]],
        ["trial", *args[1:]],
        [args[0], "43", *args[2:]],
        [*args[:2], "a" * 40, args[3]],
    ):
        with pytest.raises(Hold):
            packet.main(change + offline)
    with pytest.raises(Hold, match="Untrusted trial report"):
        packet.main(args + ["--offline-digest", digest(b"other")])
    raw = report.read_bytes()
    doc["identity"]["jobs"].pop("plan")
    report.write_bytes(_canonical(doc))
    with pytest.raises(Hold, match="artifact set"):
        packet.main(args + ["--offline-digest", digest(report.read_bytes())])
    report.write_bytes(b"null")
    with pytest.raises(Hold, match="Invalid trial report"):
        packet.main(args + ["--offline-digest", digest(b"null")])
    report.write_bytes(raw)
    index = store.root / "objects" / doc["apps"][app]["index"][7:]
    moved = tmp_path / "index"
    index.rename(moved)
    with pytest.raises(Hold):
        packet.main(args + offline)
    assert not index.exists()
    moved.rename(index)
    candidate = next(
        v for k, v in doc["identity"]["artifacts"].items() if k.startswith("candidate-")
    )
    (store.root / "objects" / candidate["digest"][7:]).unlink()
    with pytest.raises(Hold):
        packet.main(args + offline)
