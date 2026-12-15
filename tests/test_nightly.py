from datetime import datetime
from pathlib import Path

import pytest

from aio_fleet import nightly

REPO = nightly.load_manifest(Path(__file__).parents[1] / "fleet.yml").repo(
    "fastcrw-aio"
)
NOW = datetime.fromisoformat("2026-12-07T05:37:00Z")


def release(tag, hour, **opts):
    return {
        "tag_name": tag,
        "published_at": f"2026-12-06T{hour}:05:00Z",
        "prerelease": False,
        "draft": False,
        **opts,
    }


def test_prior_and_pinned_annotated_tag(monkeypatch):
    seen = []

    def history(repo):
        if repo == REPO.github_repo:
            return [
                release("v0.52.0-aio.3", 12),
                release("v0.52.0-aio.4", 13),
                release("v0.53.0-aio.1", 14),
            ]
        return [
            release("v0.54.0", 18),
            release("v0.54.1", 19),
            release("v0.55.0", 20, prerelease=True),
        ]

    def lookup(url):
        seen.append(url)
        if len(seen) == 1:
            return {"object": {"type": "tag", "sha": "f" * 40}}
        return {"object": {"type": "commit", "sha": "a" * 40}}

    monkeypatch.setattr(nightly, "release_history", history)
    monkeypatch.setattr(nightly, "http_json", lookup)
    result = nightly.discover(REPO, NOW)
    assert result["previous"] == ["v0.53.0-aio.1", "v0.52.0-aio.4"]
    assert result["candidate"]["upstream_sha"] == "a" * 40
    assert seen[0].endswith("/git/ref/tags/v0.54.1")
    assert result["candidate"]["included_tags"] == ["v0.54.0", "v0.54.1"]


def test_missing_metadata_stops_discovery(monkeypatch):
    monkeypatch.setattr(nightly, "release_history", lambda _: [])
    with pytest.raises(ValueError, match="no prior"):
        nightly.discover(REPO, NOW)
    monkeypatch.setattr(nightly, "prior_releases", lambda _: ["v0.53.0-aio.1"])
    with pytest.raises(ValueError, match="tag-only"):
        nightly.discover(REPO, NOW)


@pytest.mark.parametrize("name", ["gbrain-aio", "honcho-aio", "fastcrw-aio"])
def test_real_manifest_primary_source(monkeypatch, name):
    repo = nightly.load_manifest(Path(__file__).parents[1] / "fleet.yml").repo(name)
    monkeypatch.setattr(nightly, "prior_releases", lambda _: ["v1.0.0-aio.1"])
    monkeypatch.setattr(nightly, "release_history", lambda _: [release("v1.0.0", 10)])
    assert nightly.discover(repo, NOW)["candidate"] is None
