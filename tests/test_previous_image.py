"""Recovery can use only the complete observed and tested predecessor."""

import io
import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_locked_archive import APP, KEY, PLATFORM, Service, bundle
from test_offline_qualification import signed_bundle
from test_release_rollback import fixture

from aio_fleet import locked_archive as cloud
from aio_fleet import previous_image as old
from aio_fleet.evidence_store import EvidenceStore, _canonical
from aio_fleet.promotion import Hold
from aio_fleet.qualified_transfer import digest, hash_file


@pytest.mark.parametrize(
    "fault", ["", "omit_child", "omit_layer", "origin", "pin", "tag"]
)
def test_single_platform_upgrade_escrows_entire_dual_index(tmp_path, fault):
    store = EvidenceStore(tmp_path / "store")
    pins = []

    def add(doc, media):
        key, size = store.receipt(doc)
        pins.append((key, size))
        return {"digest": key, "size": size, "mediaType": media}

    children = []
    history = {}
    for arch in ["amd64", "arm64"]:
        cfg = add({"architecture": arch}, "application/vnd.oci.image.config.v1+json")
        layer = add({"file": arch}, "application/vnd.oci.image.layer.v1.tar")
        child = add(
            {
                "schemaVersion": 2,
                "mediaType": old.registry.MANIFEST,
                "config": cfg,
                "layers": [layer],
            },
            old.registry.MANIFEST,
        )
        child["platform"] = {"os": "linux", "architecture": arch}
        children.append(child)
        history["linux/" + arch] = child["digest"]
    previous = add(
        {"schemaVersion": 2, "mediaType": old.registry.INDEX, "manifests": children},
        old.registry.INDEX,
    )["digest"]
    current, older = "v3.3.0-aio.2", "v3.3.0-aio.1"
    candidate = digest(b"candidate")
    baseline = dict.fromkeys(("dockerhub", "ghcr"), previous)
    source = {
        "indexes": {"latest": previous, current: previous, older: digest(b"older")},
        "previous": baseline,
        "history": {current: history, older: dict.fromkeys(history, digest(b"other"))},
    }
    envelope = {
        "index": candidate,
        "previous": baseline,
        "repo": "wgross19/honcho-aio",
        "qualification": {"candidate": {PLATFORM: candidate}},
    }
    upgrades = {t: {"from": v[PLATFORM]} for t, v in source["history"].items()}
    form = {
        "origin": digest(_canonical(source)),
        "platforms": {PLATFORM: {"upgrades": upgrades}},
    }
    proof = {"approved_source": source, "attestation": {"document": form}}
    if fault in ("omit_child", "omit_layer"):
        missing = child if fault == "omit_child" else layer
        pins = [p for p in pins if p[0] != missing["digest"]]
    elif fault == "origin":
        form["origin"] = candidate
    elif fault == "pin":
        history.pop("linux/arm64")
        form["origin"] = digest(_canonical(source))
    elif fault == "tag":
        upgrades[current]["from"] = candidate
    if fault:
        with pytest.raises(Hold):
            old.from_bundle(store, envelope, proof, pins)
        return
    layout = tmp_path / "original"
    assert old.from_bundle(store, envelope, proof, pins, output=layout) == set(pins)
    for key, _ in pins:
        assert "sha256:" + hash_file(layout / "blobs/sha256" / key[7:]) == key


def previous(store, doc):
    key = doc["previous"]["dockerhub"]
    raw = (store.root / "objects" / key[7:]).read_bytes()
    return key, json.loads(raw)["manifests"][0]["digest"]


@pytest.mark.parametrize(
    "fault",
    [
        "omit_index",
        "omit_previous_child",
        "platform",
        "tag",
        "moved",
        "same",
        "conflict",
    ],
)
def test_no_archive_writes_before_prior_is_verified(tmp_path, fault):
    store, repo, key, env, proof, pins = bundle(tmp_path)
    envelope = cloud._document(store, env)
    data = cloud._document(store, proof)
    prior, child = previous(store, envelope)
    upgrades = data["attestation"]["document"]["platforms"][PLATFORM]["upgrades"]
    if fault == "omit_index":
        pins = [x for x in pins if x[0] != prior]
    elif fault == "omit_previous_child":
        pins = [x for x in pins if x[0] != child]
    elif fault == "platform":
        del data["attestation"]["document"]["platforms"][PLATFORM]
    elif fault == "tag":
        upgrades.clear()
    elif fault == "moved":
        upgrades["v1.1.1-aio.1"]["from"] = envelope["qualification"]["candidate"][
            PLATFORM
        ]
    elif fault == "same":
        envelope["previous"] = dict.fromkeys(envelope["previous"], envelope["index"])
    else:
        envelope["previous"]["ghcr"] = envelope["index"]
    pins = [x for x in pins if x not in (env, proof)]
    remote = Service()
    with pytest.raises(Hold):
        cloud.save(
            remote.open(),
            store,
            repo,
            key,
            store.receipt(envelope),
            store.receipt(data),
            pins,
        )
    assert not remote.uploads


@pytest.mark.parametrize(
    "fault",
    ["version", "wrong_reader", "damaged", "receipt", "symlink", "partial", None],
)
def test_two_offline_images_after_primary_loss(tmp_path, monkeypatch, fault):
    args, public = signed_bundle(tmp_path)
    _, repo, key = args[:3]
    remote = Service()
    pin = cloud.save(remote.open(), *args)
    fresh = EvidenceStore(tmp_path / "rescue")
    with pytest.raises(Hold, match="separate"):
        cloud.restore(remote.open(), fresh, repo, key, pin)
    approval = Service("restore")
    backup = Service("rescue")
    approval.items = deepcopy(remote.items)
    backup.items = deepcopy(remote.items)
    remote.items.clear()
    record, _, _ = cloud.restore(
        approval.open(), EvidenceStore(tmp_path / "check"), repo, key, pin
    )
    receipt, doc, _ = cloud.restore(backup.open(), fresh, repo, key, pin)
    backup.items.clear()
    approval.items.clear()
    assert record["versions"] == receipt["versions"]
    monkeypatch.setattr(
        old.registry, "_response", lambda *a, **k: pytest.fail("network access")
    )
    monkeypatch.setattr(cloud, "command", lambda *a, **k: pytest.fail("cloud access"))
    root = fresh.root / "images"
    prior, child = previous(fresh, doc)
    if fault == "version":
        record["versions"] = digest(b"wrong")
    if fault == "wrong_reader":
        receipt["origin"] = "read"
    if fault == "receipt":
        receipt["objects"] += 1
    if fault == "damaged":
        (fresh.root / "objects" / child[7:]).unlink()
    if fault == "symlink":
        root.symlink_to(tmp_path / "unexpected")
    if fault == "partial":
        monkeypatch.setattr(old, "hash_file", lambda file: "0" * 64)

    def export():
        return cloud.export_rescue(
            fresh, repo, key, receipt, record["versions"], public
        )

    if fault is not None:
        with pytest.raises((Hold, OSError)):
            export()
        assert not root.exists() and not (tmp_path / "unexpected").exists()
        return

    report = export()
    assert report["qualification"]["artifacts"] == 2
    assert not backup.uploads
    assert not (fresh.root / "bindings" / f"production-{APP}-{KEY}").exists()
    for name, expected, ref in (
        ("previous", prior, "previous"),
        ("candidate", doc["index"], "sealed"),
    ):
        layout = root / name
        assert json.loads((layout / "oci-layout").read_bytes()) == {
            "imageLayoutVersion": "1.0.0"
        }
        (entry,) = json.loads((layout / "index.json").read_bytes())["manifests"]
        assert entry["digest"] == expected
        assert entry["annotations"]["org.opencontainers.image.ref.name"] == ref
        paths = list((layout / "blobs/sha256").iterdir())
        assert report[name] == [expected, len(paths)]
        assert expected[7:] in {p.name for p in paths}
        for path in paths:
            original = fresh.root / "objects" / path.name
            assert path.is_file() and not path.is_symlink()
            assert path.stat().st_ino != original.stat().st_ino
            assert path.read_bytes() == original.read_bytes()
            assert hash_file(path) == path.name
    with pytest.raises(Hold, match="fresh"):
        export()


@pytest.mark.parametrize("fault", ["two", "foreign", "different", "missing", None])
def test_actual_latest_can_be_a_manual_ship(tmp_path, fault):
    item, _ = fixture(tmp_path)
    src = {
        "indexes": {"latest": item["previous"], item["tag"]: item["previous"]},
        "previous": dict.fromkeys(("dockerhub", "ghcr"), item["previous"]),
        "history": {item["tag"]: item["history"]},
    }
    if fault == "two":
        src["indexes"]["v1.2-aio.1"] = item["previous"]
        src["history"]["v1.2-aio.1"] = item["history"]
    elif fault == "foreign":
        src["previous"]["dockerhub"] = item["index"]
    elif fault == "different":
        src["indexes"]["latest"] = item["index"]
    elif fault == "missing":
        src["history"].clear()
    if fault:
        with pytest.raises(Hold):
            old.target(src)
        return
    assert old.target(src) == {k: item[k] for k in ("previous", "tag", "history")}


@pytest.mark.parametrize("media", [old.registry.MANIFEST, old.DOCKER_IMAGE])
def test_legacy_single_image_roundtrip(tmp_path, media):
    store = EvidenceStore(tmp_path / "prior")
    data = {}

    def descriptor(raw):
        key = digest(raw)
        data[key] = raw
        return {"digest": key, "size": len(raw)}

    raw = _canonical(
        {
            "schemaVersion": 2,
            "mediaType": media,
            "config": descriptor(b"config"),
            "layers": [descriptor(b"layer")],
        }
    )
    root = descriptor(raw)["digest"]
    item = {"previous": root, "tag": "v1.0-aio.1", "history": {PLATFORM: root}}
    data.update({"latest": raw, item["tag"]: raw})

    def verify_object(key, size, *, retain=None):
        assert digest(data[key]) == key and len(data[key]) == size
        if retain is not None:
            retain.ingest(io.BytesIO(data[key]), key, size)

    clients = [
        SimpleNamespace(read=data.get, verify_object=verify_object) for _ in range(2)
    ]
    pins, found = old.capture(store, clients, item)
    assert found == media and len(pins) == 3
    data.clear()
    out = tmp_path / "output"
    assert old.replay(store, root, dict(pins), [item["history"]], output=out) == set(
        pins
    )
    assert (out / "blobs/sha256" / root[7:]).read_bytes() == raw
    with pytest.raises(Hold):
        old.replay(store, root, dict(pins), [{PLATFORM: root, "linux/arm64": root}])
