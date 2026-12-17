import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
import test_production_publish as production
from test_sealed_transfer import build

from aio_fleet import registry_transport as t
from aio_fleet import release_dispatch as dispatch
from aio_fleet import release_rollback as r
from aio_fleet.evidence_store import EvidenceStore
from aio_fleet.promotion import Hold, immutable_tags


@pytest.mark.parametrize(
    "change",
    [
        {"data": "e30"},
        {"data": "e30=\n"},
        {"size": True},
        {"size": 1},
        {"digest": t.digest(b"[]")},
        {"mediaType": t.MANIFEST},
        {"urls": []},
        {"data": "W10=", "digest": t.digest(b"[]")},
        None,
    ],
)
def test_only_canonical_empty_inline_descriptor(change):
    d = {
        "data": "e30=",
        "digest": t.digest(b"{}"),
        "size": 2,
        "mediaType": "application/vnd.oci.empty.v1+json",
    }
    if change:
        with pytest.raises(Hold):
            r.previous_image.descriptor({**d, **change})
    else:
        assert r.previous_image.descriptor(d) == (t.digest(b"{}"), 2)


@pytest.mark.parametrize("truncated", [False, True])
def test_amd_only_rollback_preserves_dual_honcho_predecessor(monkeypatch, truncated):
    from test_field_evidence import (
        ARM,
        BROKEN,
        NOW,
        WORKING,
        field,
        filled,
        honcho_history,
    )

    repo, source, proof = honcho_history(dual=False)
    previous = source["previous"]["ghcr"]
    source["indexes"] = {
        WORKING: previous,
        "latest": previous,
        BROKEN: t.digest(b"old"),
    }
    source["base"] = "1" * 40
    form = filled(repo, source, proof)
    state = field.measurements(repo, source, proof, form, NOW, {})
    if truncated:
        del source["history"][WORKING][ARM]
    prior = {k: v for k, v in source.items() if k not in ("base", "state")}
    doc = {"storage": {"fixture": True}}
    key = proof["reservation"]
    row = {
        "app": repo.name,
        "reservation": key,
        "source": r.transaction(source),
        "policy": r.transaction(doc["storage"]),
    }
    tags = list(immutable_tags(state))
    image = {
        "index": t.digest(b"new"),
        "platforms": state["candidate"],
        "source": state["main_sha"],
        "previous": source["previous"],
        "tags": tags,
    }
    active = {
        "origin": {**prior, "base": source["base"]},
        "records": {
            "source": source,
            "build": {"index": image["index"], "state": state, "custody": row},
            "evidence": row,
        },
        "image": image,
        "verified": [name + "/" + tag for name in r.REGISTRIES for tag in tags],
    }
    data = {"active": active, "initial": prior, "floor": WORKING}
    ledger = SimpleNamespace(repo=repo, data=data)
    monkeypatch.setattr(r.publish, "source_record", lambda *args: (None, source))
    if truncated:
        with pytest.raises(Hold, match="delivery evidence"):
            r.plan(ledger, doc, key, previous)
        return
    target = r.plan(ledger, doc, key, previous)
    assert target["tag"] == WORKING and target["previous"] == previous
    assert target["history"] == source["history"][WORKING]
    assert ARM in target["history"] and ARM not in target["candidate"]


def test_rollback_requires_reviewed_origin_and_bound_immutable_pair(
    tmp_path, monkeypatch
):
    f = production.fixture(tmp_path, monkeypatch)
    active = f.ledger.data["active"]
    previous = f.old[4]

    def derive():
        return r.plan(f.ledger, f.config, f.key, previous)

    with pytest.raises(Hold):
        derive()
    tags = list(immutable_tags(f.state))
    active["image"] = {
        "index": f.index,
        "platforms": f.state["candidate"],
        "source": f.state["main_sha"],
        "previous": f.source["previous"],
        "tags": tags,
    }
    active["records"].update(
        build={"index": f.index, "state": f.state, "custody": f.row}, evidence=f.row
    )
    active["verified"] = [name + "/" + tag for name in r.REGISTRIES for tag in tags]
    frozen = deepcopy(active)
    plan = derive()
    assert plan["previous"] == previous and plan["tag"] == f.source["floor"]
    with pytest.raises(Hold):
        r.plan(f.ledger, f.config, f.key, f.index)
    for part in (
        "smoke",
        "github_release",
        "listing",
        "rollback",
        "restored",
        "unknown",
    ):
        active["records"][part] = {"changed": True}
        with pytest.raises(Hold):
            derive()
        del active["records"][part]
    for path, bad in (
        (("image", "index"), previous),
        (("image", "tags"), tags[:-1]),
        (("records", "evidence", "source"), "other"),
        (("verified",), active["verified"][:-1]),
        (("origin", "floor"), "other"),
    ):
        changed = deepcopy(frozen)
        table = changed
        for name in path[:-1]:
            table = table[name]
        table[path[-1]] = bad
        f.ledger.data["active"] = changed
        with pytest.raises(Hold):
            derive()
    f.ledger.data["active"] = active
    assert derive() == plan


@pytest.mark.parametrize(
    "path", ["/git/ref/tags/", "/releases/tags/", "history", "head", None]
)
def test_no_unwinding_announced_release(monkeypatch, path):
    repo = SimpleNamespace(github_repo="wgross19/fastcrw-aio")
    item = {
        "floor": ["v1.1-aio.1", "v1.0-aio.1"],
        "version": "v2.0-aio.1",
        "source": "a" * 40,
    }
    monkeypatch.setattr(
        r.listing,
        "prior_releases",
        lambda _: [] if path == "history" else item["floor"],
    )
    monkeypatch.setattr(
        r.control.chain, "tip", lambda _: "b" * 40 if path == "head" else item["source"]
    )

    def read(method, where, missing):
        assert method == "GET" and missing
        return {} if path and path in where else None

    monkeypatch.setattr(r.listing, "reader", read)
    if path is None:
        r.before_release(repo, item)
    else:
        with pytest.raises(Hold):
            r.before_release(repo, item)


def fixture(tmp_path):
    old = build(EvidenceStore(tmp_path / "old"), "old")
    new = build(EvidenceStore(tmp_path / "new"))
    objects = {
        "sha256:" + p.name: p.read_bytes() for p in (old[0].root / "objects").iterdir()
    }
    tag = "sha-" + "7" * 40
    item = {
        "previous": old[4],
        "history": old[-1],
        "index": new[4],
        "candidate": new[-1],
        "tag": tag,
        "immutable": ["v2.0-aio.1", "sha-" + "8" * 40, "v2.0"],
    }
    with new[0].open(new[4], new[5]) as stream:
        raw = stream.read()
    tags = {
        **objects,
        tag: objects[old[4]],
        "latest": raw,
        **dict.fromkeys(item["immutable"], raw),
    }
    return item, tags


@pytest.mark.parametrize("fault", ["absent", "moving", "bad_size", None])
def test_read_only_rehearsal(tmp_path, monkeypatch, fault):
    item, tags = fixture(tmp_path)
    tag = item["tag"]
    tags["latest"] = tags[tag]
    old = tags[tag]

    def verify_object(key, size, *, retain=None):
        if fault == "bad_size" or len(tags[key]) != size:
            raise Hold("Bad blob")
        if retain is not None:
            import io

            retain.ingest(io.BytesIO(tags[key]), key, size)

    def read(ref):
        if fault == "absent" and ref == item["previous"]:
            return None
        if fault == "moving" and ref == "latest":
            tags[tag] = b"changed"
        return tags.get(ref)

    def client(host, path, access, guard):
        assert isinstance(access, r.origin.Anonymous) and not guard()
        return SimpleNamespace(read=read, verify_object=verify_object)

    monkeypatch.setattr(t, "Endpoint", client)
    repo = SimpleNamespace(name="fastcrw-aio")
    history = {
        "app": repo.name,
        "indexes": {"latest": t.digest(old), tag: t.digest(old)},
        "previous": dict.fromkeys(("ghcr", "dockerhub"), t.digest(old)),
        "history": {tag: item["history"]},
    }
    if fault is not None:
        with pytest.raises(Hold):
            r.rehearsal(repo, history)
        return
    assert r.rehearsal(repo, history)["manifests"] == dict.fromkeys(
        r.REGISTRIES, t.INDEX
    )


@pytest.mark.parametrize(
    "broken", ["index", "previous", "child", "layer", "config", "foreign", "size", None]
)
def test_authenticate_entire_old_image(tmp_path, broken):
    item, objects = fixture(tmp_path)
    raw = objects[item["previous"]]
    child = json.loads(raw)["manifests"][0]["digest"]
    manifest = json.loads(objects[child])
    if broken == "index":
        raw += b" "
    if broken == "previous":
        item["history"] = {}
    if broken == "child":
        del objects[child]
    if broken == "layer":
        objects[manifest["layers"][0]["digest"]] = b"wrong"
    if broken == "config":
        del objects[manifest["config"]["digest"]]
    if broken in ("foreign", "size"):
        data = json.loads(raw)
        data["manifests"][0].update(
            {"urls": ["http://foreign"]} if broken == "foreign" else {"size": -1}
        )
        raw = json.dumps(data).encode()
        item["previous"] = t.digest(raw)
    verified = []

    def check(key, size):
        if (
            key not in objects
            or len(objects[key]) != size
            or t.digest(objects[key]) != key
        ):
            raise Hold("damaged blob")
        verified.append(key)

    endpoint = SimpleNamespace(read=objects.get, verify_object=check)
    if broken is not None:
        with pytest.raises(Hold):
            r.graph(endpoint, raw, item)
    else:
        assert r.graph(endpoint, raw, item) == t.INDEX
        assert len(verified) == 5


@pytest.mark.parametrize(
    "fault", ["old", "latest", "immutable", "missing", "changed_tag", None]
)
def test_manual_previous_tag_and_partial_delivery(tmp_path, fault):
    item, tags = fixture(tmp_path)
    other = tags.copy()
    other["latest"] = tags[item["previous"]]
    if fault == "old":
        del other[item["previous"]]
    if fault == "latest":
        other["latest"] = b"other"
    if fault == "missing":
        del other["latest"]
    if fault == "immutable":
        del other[item["immutable"][2]]
    if fault == "changed_tag":
        other[item["tag"]] = tags["latest"]
    targets = [SimpleNamespace(read=m.get) for m in (tags, other)]
    if fault is not None:
        with pytest.raises(Hold):
            r.snapshot(item, targets)
        return
    seen, saved = r.snapshot(item, targets)
    assert seen == {"dockerhub": item["index"], "ghcr": item["previous"]}
    assert saved == [tags[item["previous"]]] * 2


@pytest.mark.parametrize(
    "op,stage",
    [
        ("promote", "rollback"),
        ("rollback", "control"),
        ("rollback", "transfer"),
        ("rollback", "access"),
        ("rollback", "restore"),
    ],
)
def test_stage_separation(monkeypatch, op, stage):
    from test_release_dispatch import inputs

    for key, value in inputs(op).items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(
        dispatch.guard, "gate", lambda *a, **kw: pytest.fail("wrong writer")
    )
    with pytest.raises(Hold, match="Unexpected dispatch"):
        dispatch.main(stage)
