import json
from pathlib import Path

import pytest

from aio_fleet.channel_audit import expected, inspect_channel
from aio_fleet.manifest import load_manifest
from aio_fleet.promotion import Hold

repo = load_manifest(Path("fleet.yml")).repos["honcho-aio"]
versions = ["v3.3.0-aio.2", "v3.3.0-aio.1"]
rows = [
    {
        "app": repo.name,
        "version": v,
        "arch": a,
        "dockerhub": "sha256:" + str(i) * 64,
        "ghcr": "sha256:" + str(i) * 64,
        "matched": True,
    }
    for i, v in enumerate(versions)
    for a in ("amd64", "arm64")
]


def read(ref):
    version = ref.split(":")[-1]
    return json.dumps(
        {
            "schemaVersion": 2,
            "manifests": [
                {
                    "platform": {"os": "linux", "architecture": row["arch"]},
                    "digest": row["ghcr"],
                }
                for row in rows
                if row["version"] == (versions[0] if version == "latest" else version)
            ],
        }
    ).encode()


def test_transition_keeps_each_versions_exact_platform_set():
    new = "v3.8.0-aio.1"
    current = dict(rows[0], version=new)
    mixed = [current, *rows[:2]]
    result = expected(repo, [new, versions[0]], mixed)
    assert set(result[new]) == {"linux/amd64"}
    assert set(result[versions[0]]) == {"linux/amd64", "linux/arm64"}
    for bad in (mixed[:-1], [*mixed, dict(rows[1], version=new)]):
        with pytest.raises(Hold, match="coverage"):
            expected(repo, [new, versions[0]], bad)


def test_six_reads():
    calls = []
    report = inspect_channel(
        repo, versions, rows, lambda ref: calls.append(ref) or read(ref)
    )
    assert len(set(calls)) == 6
    assert report["platforms"][versions[0]]["linux/arm64"] == rows[1]["ghcr"]


@pytest.mark.parametrize(
    "bad", [rows[1:], rows + [rows[1]], [dict(rows[0], ghcr=None), *rows[1:]]]
)
def test_incomplete_history(bad):
    with pytest.raises(Hold):
        expected(repo, versions, bad)


@pytest.mark.parametrize(
    "replacement", [None, read(versions[1]), read("latest") + b" "]
)
def test_missing_retargeted_or_byte_different(replacement):
    with pytest.raises(Hold):
        inspect_channel(
            repo,
            versions,
            rows,
            lambda ref: (
                replacement
                if ref.startswith("ghcr.io/") and ref.endswith(":latest")
                else read(ref)
            ),
        )


def legacy_pin():
    import hashlib

    return {
        "newest_release": versions[0],
        "source_tag": "sha-" + "a" * 40,
        "index": "sha256:" + hashlib.sha256(read(versions[1])).hexdigest(),
        "platforms": expected(repo, versions, rows)[versions[1]],
    }


def historical(ref):
    return read(versions[1]) if ref.endswith(":latest") or ":sha-" in ref else read(ref)


def test_inventory_never_changes_strict_comparison():
    calls = []
    with pytest.raises(Hold, match="Unqualified") as failure:
        inspect_channel(
            repo, versions, rows, lambda ref: calls.append(ref) or historical(ref)
        )
    assert len(calls) == 6
    assert "ghcr.io" in str(failure.value) and "docker.io" in str(failure.value)
    inventory = inspect_channel(repo, versions, rows, historical, legacy_pin())
    assert inventory["additional_upgrade_required"]
    assert inventory["latest_platforms"] == legacy_pin()["platforms"]
    assert all(len(tags) == 4 for tags in inventory["manifests"].values())


@pytest.mark.parametrize("suffix", [":latest", ":sha-" + "a" * 40])
def test_inventory_rejects_moved_index_even_with_same_platforms(suffix):
    def moved(ref):
        raw = historical(ref)
        return (
            raw + b" " if ref.startswith("ghcr.io/") and ref.endswith(suffix) else raw
        )

    with pytest.raises(Hold, match="legacy index changed"):
        inspect_channel(repo, versions, rows, moved, legacy_pin())


@pytest.mark.parametrize(
    "changes",
    [{"source_tag": "latest"}, {"newest_release": versions[1]}, {"platforms": {}}],
)
def test_bad_legacy_record(changes):
    with pytest.raises(Hold):
        inspect_channel(repo, versions, rows, historical, {**legacy_pin(), **changes})
