import json
from pathlib import Path

import pytest

from aio_fleet import baselines as b


def test_native_descriptor_only(monkeypatch):
    def descriptor(arch):
        return {
            "platform": {"os": "linux", "architecture": arch},
            "digest": "sha256:" + "a" * 64,
        }

    entries = [descriptor("amd64"), descriptor("unknown")]
    monkeypatch.setattr(b, "docker", lambda *_: json.dumps({"manifests": entries}))
    assert b.resolve("dub19/foo", "v1", "amd64") == entries[0]["digest"]
    with pytest.raises(ValueError):
        b.resolve("dub19/foo", "v1", "arm64")
    entries.append(descriptor("amd64"))
    with pytest.raises(ValueError):
        b.resolve("dub19/foo", "v1", "amd64")


def test_missing_is_not_a_match(monkeypatch):
    def missing(*args):
        raise RuntimeError("offline")

    monkeypatch.setattr(b, "resolve", missing)
    repo = b.load_manifest(Path("fleet.yml")).repo("fastcrw-aio")
    observation = b.measure(repo, "v1.0.0-aio.1", "amd64")
    assert not observation["matched"]
    assert "issue" in observation
    assert not observation["minimum_established"]
