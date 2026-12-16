"""Single-host recovery must not be mistaken for independent cloud custody."""

import io
import json
import zipfile
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_archive_audit import make_pair
from test_field_evidence import NOW, filled, generate, setup
from test_hosted_receipts import APP, SHA, actions
from test_locked_archive import bundle
from test_release_build import metrics
from test_release_chain import BASE, sample
from test_sealed_transfer import PLATFORM

from aio_fleet import archive_audit, archive_release
from aio_fleet import hosted_receipts as hosted
from aio_fleet import nas_archive as nas
from aio_fleet import nas_custody as custody
from aio_fleet.evidence_store import EvidenceStore
from aio_fleet.promotion import Hold

HEAD = "e" * 40


class Local:
    def __init__(self):
        self.rows = {}
        self.reads = []
        self.dropped = None
        self.fault = None
        self.writes = 0

    def list_object_versions(self, *, Bucket, Prefix, MaxKeys, **kw):
        assert Bucket == nas.BUCKET and Prefix.startswith(nas.PREFIX)
        keys = [
            k
            for k in sorted(self.rows)
            if k.startswith(Prefix) and k > kw.get("KeyMarker", "")
        ]
        rows = [
            {"Key": k, "VersionId": self.rows[k]["VersionId"], "IsLatest": True}
            for k in keys[:3]
        ]
        if self.fault == "marker":
            return {"IsTruncated": False, "DeleteMarkers": [{}]}
        if self.fault == "short":
            return {"IsTruncated": True}
        if self.fault == "multiple" and rows:
            rows.append(rows[0])
        if len(keys) > 3:
            return {
                "IsTruncated": True,
                "Versions": rows,
                "NextKeyMarker": rows[-1]["Key"],
            }
        return {"IsTruncated": False, "Versions": rows}

    def put_object(self, **params):
        assert params["Bucket"] == nas.BUCKET and params["IfNoneMatch"] == "*"
        assert params["ServerSideEncryption"] == "AES256"
        name = params["Key"]
        assert name.startswith(nas.PREFIX) and name not in self.rows
        raw = params["Body"].read()
        self.writes += 1
        pin = (hosted.digest(raw), len(raw))
        assert params["ContentLength"] == len(raw) and params[
            "ChecksumSHA256"
        ] == nas._checksum(pin)
        version = "v" + str(self.writes)
        self.rows[name] = {**params, "Body": raw, "VersionId": version}
        if self.dropped == self.writes:
            raise OSError("lost acknowledgement")
        return {"ChecksumSHA256": params["ChecksumSHA256"], "VersionId": version}

    def head_object(self, Bucket, Key, VersionId, ChecksumMode):
        assert Bucket == nas.BUCKET and ChecksumMode == "ENABLED"
        row = self.rows[Key]
        assert row["VersionId"] == VersionId
        return {k: v for k, v in row.items() if k != "Body"}

    def get_object(self, **params):
        key = params["Key"]
        row = self.head_object(**params)
        self.reads.append(key)
        content = self.rows[key]["Body"]
        if self.fault == "bytes":
            content = b"!" + content[1:]
        if self.fault == "cipher":
            row["ServerSideEncryption"] = "none"
        if self.fault == "checksum":
            row["ChecksumSHA256"] = "0"
        if self.fault == "version":
            row["VersionId"] = "other"
        if self.fault == "drift":
            self.rows[key]["VersionId"] = "newer"
        return {**row, "Body": io.BytesIO(content)}


def claim(source):
    _, entry, _ = sample()
    plan = entry["plan"]
    plan["previous"] = source["versions"]
    selected = plan["candidate"]
    return {
        "plan_id": custody.transaction(plan),
        "plan": plan,
        "slot": selected["slot"],
        "version": source["state"]["version"],
        "upstream_sha": selected["upstream_sha"],
        "closed": entry["closed"],
        "origin": custody.transaction(
            {k: v for k, v in source.items() if k != "state"}
        ),
    }


def example(tmp_path, monkeypatch):
    raw, repo, key, envelope, prior_proof, _ = bundle(tmp_path)
    store = EvidenceStore(tmp_path / "assembled")
    _, source, _ = setup(APP)
    source_sha = source["state"]["main_sha"]
    version = source["state"]["version"]
    with raw.open(*envelope) as f:
        source["previous"] = json.load(f)["previous"]
    tag = "v1.1.1-aio.1"
    prior = source["previous"]["dockerhub"]
    source["indexes"] = {
        "latest": prior,
        tag: prior,
        "v1.1.0-aio.1": "sha256:" + "7" * 64,
    }
    with raw.open(*prior_proof) as f:
        source["history"][tag][PLATFORM] = json.load(f)["attestation"]["document"][
            "platforms"
        ][PLATFORM]["upgrades"][tag]["from"]
    source.update(
        app=APP,
        closed="2026-12-11",
        floor=tag,
        versions=list(source["history"]),
        base=BASE,
    )
    key = custody.transaction(claim(source))
    monkeypatch.setitem(
        archive_audit.FIXTURES, APP, (source_sha, *archive_audit.FIXTURES[APP][1:])
    )
    pair = make_pair(
        tmp_path,
        None,
        APP,
        "amd64",
        labels={
            "org.opencontainers.image.revision": source_sha,
            "org.opencontainers.image.version": version,
        },
    )
    with zipfile.ZipFile(pair["observation"]) as f:
        facts = json.loads(f.read("candidate.json"))
    with zipfile.ZipFile(pair["observation"], "w") as out:
        out.writestr(
            "native.json",
            json.dumps(
                {
                    "reservation": key,
                    "version": version,
                    "facts": facts,
                    "workload": metrics(APP, facts["config"]),
                }
            ),
        )
    jobs, artifacts, records = actions()
    observed = hosted.observe(
        42, hosted.WORKFLOW, SHA, jobs, artifacts, records.__getitem__
    )
    for name, row in observed["artifacts"].items():
        path = pair["build" if name.startswith("candidate-") else "observation"]
        row.update(digest=hosted.digest(path.read_bytes()), size=path.stat().st_size)
        with path.open("rb") as f:
            store.ingest(f, row["digest"], row["size"])
    monkeypatch.setattr(custody.field, "observe", lambda *args: deepcopy(observed))
    build, _ = custody.field.inspect_run(store, repo, source, key, 42, SHA)
    signer, sign = generate(tmp_path)
    directory = tmp_path / "reader"
    directory.mkdir()
    recovery, approve = generate(directory)
    signed = sign(filled(repo, source, build))

    def read(ref):
        pin = prior if ref in ("latest", tag) else ref
        return (raw.root / "objects" / pin[7:]).read_bytes()

    def verify(key, size, *, retain=None):
        with raw.open(key, size) as stream:
            if retain is not None:
                retain.ingest(stream, key, size)

    def clients(app, access, guard):
        assert (
            app == repo.name and isinstance(access, custody.Anonymous) and not guard()
        )
        return [SimpleNamespace(read=read, verify_object=verify) for _ in range(2)]

    monkeypatch.setattr(custody.previous_image, "endpoints", clients)
    root = custody.assemble(store, repo, key, source, SHA, 42, signed, signer, NOW)
    return store, repo, key, root, signer, recovery, approve, source


def test_offline_readback_requires_all_native_bytes_and_separate_keys(
    tmp_path, monkeypatch
):
    store, repo, key, root, attestor, recovery, approve, source = example(
        tmp_path, monkeypatch
    )
    local = Local()
    local.dropped = 3
    with pytest.raises(OSError, match="lost"):
        nas.stage(local, store, repo, key, root)
    assert len(local.rows) == 3 and not any(
        k.endswith("/inventory") for k in local.rows
    )
    receipt = nas.stage(local, store, repo, key, root)
    assert list(local.rows)[-1].endswith("/inventory")
    assert nas.stage(local, store, repo, key, root) == receipt and local.writes == len(
        local.rows
    )
    monkeypatch.setattr(
        custody.field, "observe", lambda *args: pytest.fail("online fetch")
    )
    restored = EvidenceStore(tmp_path / "recovery")
    doc = custody.recover(
        local, restored, repo, key, receipt, HEAD, SHA, 42, attestor, recovery
    )
    assert set(local.reads) == local.rows.keys()
    assert doc["receipt"]["origin"] == "unraid-single-host"
    signature = approve(doc, custody.NAMESPACE)
    assert custody.verify_response(signature, doc, recovery) == doc["recovery"]
    with pytest.raises(Hold):
        custody.verify_response(approve(doc), doc, recovery)
    with pytest.raises(Hold):
        custody.verify_response(signature, {**doc, "ledger": "1" * 40}, recovery)
    with pytest.raises(Hold):
        custody.validate_keys(attestor, attestor)
    with pytest.raises(Hold):
        archive_release._custody(
            receipt, repo, key, source, {"archive": {"policy": nas.FINGERPRINT}}, SHA, 9
        )
    with pytest.raises(Hold, match="clean"):
        nas.restore(local, restored, repo, key, receipt)


@pytest.mark.parametrize(
    "fault",
    ["bytes", "version", "cipher", "checksum", "short", "marker", "multiple", "drift"],
)
def test_ambiguous_storage_or_damaged_read_never_proves_recovery(tmp_path, fault):
    store, repo, key, env, proof, pins = bundle(tmp_path)
    root = nas.prepare(store, repo, key, env, proof, pins)
    local = Local()
    receipt = nas.stage(local, store, repo, key, root)
    local.fault = fault
    with pytest.raises(Hold):
        nas.restore(local, EvidenceStore(tmp_path / "recovery"), repo, key, receipt)


def test_exact_local_operations_only():
    prefix = nas._prefix("gbrain-aio", "a" * 64)
    key = prefix + "inventory"
    published = "releases/gbrain-aio/" + "d" * 64 + ".tar"
    root = nas.ENDPOINT + "/" + nas.BUCKET

    def check(
        method, name, query="", role="worker", *, retire=None, origin=root, headers=None
    ):
        request = SimpleNamespace(
            url=origin + ("/" + name if name else "") + query,
            method=method,
            headers=headers
            if headers is not None
            else {"If-None-Match": "*", "x-amz-server-side-encryption": "AES256"},
        )
        nas.check_request(request, role, retire)

    check("PUT", key)
    exact = "?versionId=1"
    approved = {key: "1"}
    check("DELETE", key, exact, retire=approved)
    for role in ("recovery", "worker"):
        check("GET", "", f"?versions&max-keys=1000&prefix={prefix}", role)
        check("HEAD", key, exact, role)
        check("GET", published, exact, role)
    for call in [
        lambda: check("PUT", key, headers={}),
        lambda: check("PUT", key, role="recovery"),
        lambda: check("PUT", key, retire=approved),
        lambda: check("PUT", published),
        lambda: check("GET", key),
        lambda: check("GET", key + "%2f..", exact),
        lambda: check("GET", key, exact, origin=root.replace("127.0.0.1", "localhost")),
        lambda: check("GET", key, exact + "&versionId=2"),
        lambda: check("GET", key, "?versionId=null"),
        lambda: check("GET", "", "?versions&max-keys=1000&prefix=evidence-v1/"),
        lambda: check(
            "GET",
            "",
            "?versions&max-keys=1000&prefix=" + prefix + "&key-marker=releases/",
        ),
        lambda: check("POST", key, exact),
        lambda: check("DELETE", key, exact),
        lambda: check("DELETE", key, exact, "recovery", retire=approved),
        lambda: check("DELETE", key, "?versionId=2", retire=approved),
        lambda: check("DELETE", key, retire=approved),
        lambda: check("DELETE", published, exact, retire={published: "1"}),
    ]:
        with pytest.raises(Hold):
            call()
