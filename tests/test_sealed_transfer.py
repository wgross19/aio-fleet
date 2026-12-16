"""Construct local OCI objects, with fresh hashes even for invalid statements."""

import gzip
import io
import os
import subprocess

import pytest
from test_public_release import complete
from test_release_ledger import setup

from aio_fleet import sealed_transfer as st
from aio_fleet.evidence_store import EvidenceStore
from aio_fleet.image_statements import BUILDKIT, PROVENANCE, SBOM

APP = "fastcrw-aio"
PLATFORM = "linux/amd64"


def build(store, mark="new", fault=None, *, labels=None):
    def save(data, media, **kw):
        raw = data if isinstance(data, bytes) else st.encode(data)
        key = st.digest(raw)
        if media != fault:
            store.ingest(io.BytesIO(raw), key, len(raw))
        return dict(mediaType=media, digest=key, size=len(raw), **kw)

    def config(doc):
        return save(doc, "application/vnd.oci.image.config.v1+json")

    def manifest(cfg, layers, **extra):
        return save(
            dict(
                schemaVersion=2,
                mediaType=st.MANIFEST,
                config=cfg,
                layers=layers,
                **extra,
            ),
            st.MANIFEST,
        )

    platform = {"os": "linux", "architecture": "amd64"}
    tar = bytes(10240)
    cfg = config(
        dict(
            **platform,
            config={"Labels": {"fixture": mark} if labels is None else labels},
            rootfs={"type": "layers", "diff_ids": [st.digest(tar)]},
        )
    )
    layer = save(
        gzip.compress(tar, mtime=0), "application/vnd.oci.image.layer.v1.tar+gzip"
    )
    if fault == "url":
        layer["urls"] = ["https://example.invalid"]
    if fault == "size":
        layer["size"] += 1
    subject = manifest(cfg, [layer])
    key = subject["digest"]
    layers = []
    for kind, predicate in [
        (SBOM, {"spdxVersion": "SPDX-2.3", "packages": [{"name": "test"}]}),
        (
            PROVENANCE,
            {
                "buildDefinition": {
                    "buildType": BUILDKIT,
                    "internalParameters": {
                        "github_repository": "wgross19/aio-fleet",
                        "github_run_id": "42",
                    },
                },
                "runDetails": {
                    "metadata": {
                        "buildkit_metadata": {
                            "vcs": {
                                "revision": "a" * 40,
                                "source": "https://github.com/wgross19/" + APP,
                            }
                        }
                    }
                },
            },
        ),
    ]:
        statement = {
            "_type": "https://in-toto.io/Statement/v1",
            "subject": [{"digest": {"sha256": key[7:]}}],
            "predicateType": kind,
            "predicate": predicate,
        }
        layers.append(
            save(
                statement,
                "application/vnd.in-toto+json",
                annotations={"in-toto.io/predicate-type": kind},
            )
        )
    att = manifest(
        config(
            {
                "os": "unknown",
                "architecture": "unknown",
                "rootfs": {"type": "layers", "diff_ids": [d["digest"] for d in layers]},
            }
        ),
        layers,
        artifactType="application/vnd.docker.attestation.manifest.v1+json",
        subject={**subject, "size": 1} if fault == "subject" else subject,
    )
    att["platform"] = {"os": "unknown", "architecture": "unknown"}
    att["annotations"] = {
        "vnd.docker.reference.type": "attestation-manifest",
        "vnd.docker.reference.digest": key,
    }
    index = save(
        {
            "schemaVersion": 2,
            "mediaType": st.INDEX,
            "manifests": [{**subject, "platform": platform}, att],
        },
        st.INDEX,
    )
    return (store, APP, "a" * 40, "42", index["digest"], index["size"], {PLATFORM: key})


def test_stored_graph_round_trip(tmp_path):
    args = build(EvidenceStore(tmp_path / "a"))
    other = EvidenceStore(tmp_path / "b")
    with st.recover(*args) as (path, raw, count):
        assert st.retain(other, path, args[4]) == args[5]
        with st.recover(other, *args[1:]) as (second, blob, size):
            assert blob == raw and count == size == st.compare_blobs(path, second) == 8
        assert not second.exists()
    assert not path.exists()


@pytest.mark.parametrize(
    "fault",
    [
        "url",
        "size",
        "subject",
        st.MANIFEST,
        "application/vnd.oci.image.layer.v1.tar+gzip",
        "platform",
        "source",
        "run",
        "revision",
        "digest",
    ],
)
def test_fail_before_distribution(tmp_path, fault):
    args = list(build(EvidenceStore(tmp_path / "store"), fault=fault))
    if fault == "platform":
        args[-1] = {"linux/arm64": args[-1][PLATFORM]}
    if fault == "source":
        args[1] = "gbrain-aio"
    if fault == "run":
        args[3] = "41"
    if fault == "revision":
        args[2] = "d" * 40
    if fault == "digest":
        args[4] = "sha256:" + "b" * 64
    with pytest.raises(st.Hold), st.recover(*args):
        pytest.fail("unqualified graph")


def prepare(tmp_path, monkeypatch, fault=None):
    repo, state = complete(APP)
    store = EvidenceStore(tmp_path / "store")
    old = build(store, "old")
    new = build(store)
    state["candidate"] = new[-1]
    state["receipts"][PLATFORM]["digest"] = new[-1][PLATFORM]
    for k in (
        "stable_tags",
        "dockerhub",
        "ghcr",
        "published_smoke",
        "github_release",
        "catalog_merge",
        "ca_feed",
    ):
        state.pop(k)
    ledger, entry = setup(tmp_path, monkeypatch, {"repo": repo, "state": state})
    key = ledger.reserve(entry, state["version"])
    doc = {
        "repo": repo.github_repo,
        "scope": "rehearsal",
        "reservation": key,
        "qualification": state,
        "index": new[4],
        "size": new[5],
        "build_run": new[3],
        "previous": dict.fromkeys(("dockerhub", "ghcr"), old[4]),
    }
    if fault == "test":
        state["receipts"][PLATFORM]["tests"]["auth"] = "skipped"
    if fault == "scope":
        doc["scope"] = "production"
    if fault == "repo":
        doc["repo"] = "wgross19/honcho-aio"
    if fault == "index":
        doc["index"] = old[4]
    if fault == "run":
        doc["build_run"] = "43"
    pin = store.receipt(doc)
    if fault != "binding":
        store.bind("rehearsal-" + APP + "-" + key, *pin)
    locks = tmp_path.resolve() / "locks"
    locks.mkdir(mode=0o700)

    def authority(app, claim, approved):
        return fault != "authority" and (app, claim, approved) == (APP, key, pin)

    return (
        {
            "repo": repo,
            "store": store,
            "lock_root": locks,
            "pin": pin,
            "authority": authority,
        },
        old,
        new,
    )


@pytest.mark.parametrize(
    "fault",
    [
        "scope",
        "repo",
        "test",
        "binding",
        "authority",
        "run",
        "index",
        "live",
        "competing",
    ],
)
def test_refuse_without_writes(tmp_path, monkeypatch, fault):
    args, _, _ = prepare(tmp_path, monkeypatch, fault)

    def fail(*_):
        pytest.fail("unexpected registry access")

    monkeypatch.setattr(st.Skopeo, "read", fail)
    if fault == "competing":
        with st.channel_lock(args["lock_root"], APP), pytest.raises(st.Hold):
            st.distribute(**args)
    else:
        with pytest.raises(st.Hold):
            st.distribute(**args, rehearsal=fault != "live")


if os.getenv("AIO_LOOPBACK_REGISTRIES") == "1":

    def test_two_registries_from_retained_bytes(tmp_path, monkeypatch):
        args, old, new = prepare(tmp_path, monkeypatch)
        with st.recover(*old) as (layout, raw, _):
            for target in st.LOCAL:
                subprocess.run(
                    [
                        "skopeo",
                        "copy",
                        "--all",
                        "--preserve-digests",
                        "--dest-tls-verify=false",
                        "oci:" + str(layout) + ":sealed",
                        "docker://" + target + ":latest",
                    ],
                    check=True,
                )
        copy = st._Transfer.copy
        moves = []

        def interrupt(self, src, dest):
            copy(self, src, dest)
            moves.append(dest)
            if len(moves) == 3:
                raise TimeoutError

        monkeypatch.setattr(st._Transfer, "copy", interrupt)
        with pytest.raises(TimeoutError):
            st.distribute(**args)
        assert st.Skopeo(True).read(st.LOCAL[1] + ":latest") == raw
        for _ in range(2):
            assert st.distribute(**args) == dict.fromkeys(
                ("dockerhub", "ghcr"), new[-1]
            )
        assert moves == [
            repo + ":" + tag for tag in ("v1.2.3-aio.1", "latest") for repo in st.LOCAL
        ]
        for target in st.LOCAL:
            assert st.digest(st.Skopeo(True).read(target + ":latest")) == new[4]
        assert len(st.Ledger(args["repo"]).data["active"]["verified"]) == 4
