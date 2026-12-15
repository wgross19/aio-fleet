import json
from pathlib import Path

import pytest

from aio_fleet.channel_audit import expected, inspect_channel
from aio_fleet.manifest import load_manifest
from aio_fleet.promotion import Hold

repo = load_manifest(Path("fleet.yml")).repos["honcho-aio"]
versions = ["v3.3.0-aio.2", "v3.3.0-aio.1"]
rows = [
    dict(
        app=repo.name,
        version=v,
        arch=a,
        dockerhub="sha256:" + str(i) * 64,
        ghcr="sha256:" + str(i) * 64,
        matched=True,
    )
    for i, v in enumerate(versions)
    for a in ("amd64", "arm64")
]


def read(ref):
    version = ref.split(":")[-1]
    return json.dumps(
        dict(
            schemaVersion=2,
            manifests=[
                dict(
                    platform=dict(os="linux", architecture=row["arch"]),
                    digest=row["ghcr"],
                )
                for row in rows
                if row["version"] == (versions[0] if version == "latest" else version)
            ],
        )
    ).encode()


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
