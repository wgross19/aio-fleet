from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest

from aio_fleet import nightly, upstream
from aio_fleet.manifest import load_manifest

FLEET = load_manifest(Path(__file__).parents[1] / "fleet.yml")


@pytest.mark.parametrize("name", ["honcho-aio", "fastcrw-aio", "gbrain-aio"])
def test_public_pr_monitor_only_uses_closed_releases(tmp_path, monkeypatch, name):
    repo = FLEET.repo(name)
    repo = replace(repo, raw={**repo.raw, "path": str(tmp_path)})
    config = repo.raw["upstream_monitor"][0]
    key = config["version_key"]
    pin = config.get("commit_key", config.get("tarball_sha_key"))
    old = "a" * (40 if "GIT" in pin else 64)
    file = tmp_path / "Dockerfile"
    file.write_text(f"ARG {key}=v1.0.0\nARG {pin}={old}\n")

    class Clock:
        @staticmethod
        def now(tz):
            return now

    def history(repository):
        return [
            dict(
                tag_name=f"v1.0.{i}",
                draft=False,
                prerelease=i == 4,
                body="Maintenance changes",
                published_at=time,
            )
            for i, time in enumerate(
                [
                    "2026-12-10T14:40:00Z",
                    "2026-12-14T23:59:59Z",
                    "2026-12-15T00:30:00Z",
                    "2026-12-15T04:59:59Z",
                    "2026-12-15T04:59:59Z",
                    "2026-12-15T05:00:00Z",
                ]
            )
        ]

    monkeypatch.setattr(upstream, "datetime", Clock)
    monkeypatch.setattr(nightly, "prior_releases", lambda repo: ["v1.0.0-aio.1"])
    monkeypatch.setattr(nightly, "release_history", history)
    monkeypatch.setattr(
        nightly,
        "http_json",
        lambda url: {"object": {"type": "commit", "sha": "b" * 40}},
    )
    monkeypatch.setattr(upstream, "resolve_github_commit", lambda *args: "b" * 40)
    monkeypatch.setattr(upstream, "resolve_github_tarball_sha", lambda *args: "c" * 64)
    monkeypatch.setattr(
        upstream,
        "latest_github_tag",
        lambda *a, **kw: pytest.fail("unfiltered tag lookup"),
    )
    now = datetime.fromisoformat("2026-12-15T05:36:59Z")
    assert not upstream.evaluate_monitor(repo, config).version_update
    now = datetime.fromisoformat("2026-12-15T05:37:00Z")
    result = upstream.evaluate_monitor(repo, config)
    assert result.latest_version == "v1.0.3"
    assert (
        result.latest_commit == "b" * 40
        if "GIT" in pin
        else result.latest_tarball_sha == "c" * 64
    )
    monkeypatch.setattr(upstream, "resolve_github_commit", lambda *args: "d" * 40)
    with pytest.raises(ValueError, match="moved"):
        upstream.evaluate_monitor(repo, config)
    file.write_text(f"ARG {key}=v1.0.5\nARG {pin}={old}\n")
    assert not upstream.evaluate_monitor(repo, config).version_update
