import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest

from aio_fleet.promotion import Hold, Skopeo, Target, reconcile
from test_public_release import complete


def digest(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


class Store:
    rehearsal = True

    def __init__(self, raw):
        self.source = "private/fixture@" + digest(raw)
        self.data = {self.source: raw, "first:latest": b"old", "second:latest": b"old"}
        self.moves = []

    def read(self, ref):
        return self.data.get(ref)

    def copy(self, src, dst):
        self.moves.append(dst)
        self.data[dst] = self.data[src]


def example(*, dual=False):
    repo, state = complete(dual=dual)
    raw = json.dumps(
        {
            "schemaVersion": 2,
            "manifests": [
                {
                    "digest": d,
                    "platform": {"os": "linux", "architecture": p.split("/")[1]},
                }
                for p, d in state["candidate"].items()
            ],
        }
    ).encode()
    store = Store(raw)
    targets = [
        Target("dockerhub", "first", digest(b"old")),
        Target("ghcr", "second", digest(b"old")),
    ]
    return dict(
        repo=repo,
        state=state,
        source=store.source,
        digest=digest(raw),
        targets=targets,
        registry=store,
        guard=lambda: True,
        checkpoint=lambda *_: None,
    )


@pytest.mark.parametrize(
    "fault",
    [
        "unqualified",
        "lock",
        "conflict",
        "moved",
        "source",
        "architecture",
        "issuer",
        "merge",
    ],
)
@pytest.mark.parametrize("dual", [False, True])
def test_holds_before_writes(fault, dual):
    args = example(dual=dual)
    state = args["state"]
    store = args["registry"]
    if fault == "unqualified":
        del state["receipts"]["linux/amd64"]["tests"]["restore"]
    if fault == "lock":
        args["guard"] = lambda: False
    if fault == "conflict":
        store.data["second:" + state["version"]] = b"other"
    if fault == "moved":
        store.data["first:latest"] = b"other"
    if fault == "source":
        store.data[store.source] += b"x"
    if fault == "architecture":
        if dual:
            del state["candidate"]["linux/arm64"]
        else:
            state["candidate"]["linux/arm64"] = digest(b"unexpected")
    if fault == "issuer":
        state["source_pr"]["merged_issuer"] = 1
    if fault == "merge":
        del state["release_pr"]["merged_check_sha"]
    with pytest.raises(Hold):
        reconcile(**args)
    assert not store.moves


def test_lost_authority_between_stable_writes_requires_revalidation():
    args = example()
    store = args["registry"]
    args["guard"] = lambda: "first:latest" not in store.moves
    with pytest.raises(Hold, match="Channel lock"):
        reconcile(**args)
    assert store.moves[-1] == "first:latest"
    assert store.data["second:latest"] == b"old"
    args["guard"] = lambda: True
    proposal = args["state"]["release_pr"]
    proposal["merged_status"] = "failure"
    with pytest.raises(Hold, match="Qualification"):
        reconcile(**args)
    assert store.data["second:latest"] == b"old"
    proposal["merged_status"] = "success"
    reconcile(**args)
    assert store.moves.count("first:latest") == 1
    assert store.moves.count("second:latest") == 1


@pytest.mark.parametrize("after", [1, 2, 3, 4])
def test_partial_retry_is_idempotent(after):
    args = example()
    store = args["registry"]

    def checkpoint(*_):
        if len(store.moves) == after:
            raise TimeoutError

    with pytest.raises(TimeoutError):
        reconcile(**{**args, "checkpoint": checkpoint})
    reconcile(**args)
    reconcile(**args)
    assert store.moves == [
        "first:v1.2.3-aio.1",
        "second:v1.2.3-aio.1",
        "first:latest",
        "second:latest",
    ]


def test_local_adapter_never_reaches_remote():
    with pytest.raises(Hold):
        Skopeo(True).read("dub19/foo:latest")


if os.getenv("AIO_LOOPBACK_REGISTRIES") == "1":

    def test_two_disposable_registries(tmp_path, monkeypatch):
        # Real manifests, synthetic inputs. No production secrets or namespaces.
        registry = Skopeo(True)
        repo, state = complete("fastcrw-aio")
        hosts = ["127.0.0.1:5111", "127.0.0.1:5112"]
        names = [h + "/factory/test" for h in hosts]
        source = hosts[0] + "/factory/build"
        (tmp_path / "Dockerfile").write_text("FROM scratch\nCOPY marker /marker\n")
        for tag in ("old", "new"):
            (tmp_path / "marker").write_text(tag)
            subprocess.run(
                [
                    "docker",
                    "buildx",
                    "build",
                    "--platform",
                    "linux/amd64",
                    "--provenance=true",
                    "--push",
                    "-t",
                    source + ":" + tag,
                    str(tmp_path),
                ],
                check=True,
            )
        old = registry.read(source + ":old")
        raw = registry.read(source + ":new")
        index = json.loads(raw)
        platform = next(
            m["digest"]
            for m in index["manifests"]
            if m["platform"]["architecture"] == "amd64"
        )
        state["candidate"]["linux/amd64"] = platform
        state["receipts"]["linux/amd64"]["digest"] = platform
        for name in names:
            registry.copy(source + "@" + digest(old), name + ":latest")
        targets = [
            Target(r, n, digest(old)) for r, n in zip(["dockerhub", "ghcr"], names)
        ]

        from aio_fleet.release_ledger import Ledger
        from test_release_ledger import setup

        ledger, entry = setup(tmp_path, monkeypatch, dict(repo=repo, state=state))
        key = ledger.reserve(entry, state["version"])
        remote_copy = registry.copy

        def lose_first_ack(src, dest):
            remote_copy(src, dest)
            if dest == names[0] + ":latest":
                raise TimeoutError

        args = (key, state, source + "@" + digest(raw), digest(raw), targets)
        monkeypatch.setattr(registry, "copy", lose_first_ack)
        with pytest.raises(TimeoutError):
            ledger.distribute(*args, registry, lambda: True)
        assert registry.read(names[0] + ":latest") == raw
        assert registry.read(names[1] + ":latest") == old
        # Recreate both adapters, with only the Git ledger and live registries.
        resumed = Ledger(repo)
        assert len(resumed.data["active"]["verified"]) == 2
        verified = resumed.distribute(*args, Skopeo(True), lambda: True)
        state.update(verified)
        state["stable_tags"] = verified
        assert all(registry.read(n + ":latest") == raw for n in names)
        resumed.close(key, state)
        assert Ledger(repo).data["floor"] == state["version"]
