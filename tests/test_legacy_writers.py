"""Enforce channel ownership on live maintenance paths before any effects."""

import json
import subprocess
from argparse import Namespace
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from aio_fleet import cli, registry, upstream
from aio_fleet import publisher_policy as policy
from aio_fleet.manifest import load_manifest

ROOT = Path(__file__).resolve().parents[1]
APP = "honcho-aio"
IMAGE = "dub19/" + APP
MANIFEST = ROOT / "fleet.yml"


def forbidden(*args, **kwargs):
    pytest.fail("Attempted a side effect before checking channel ownership")


@pytest.fixture
def channel(tmp_path, monkeypatch):
    monkeypatch.setattr(
        policy, "__file__", str(tmp_path / "src/aio_fleet/publisher_policy.py")
    )
    for module, functions in (
        (
            cli,
            [
                "_registry_publish_environment",
                "verify_registry_tags",
                "_run_streaming",
                "monitor_repo",
                "sync_catalog_assets",
                "compute_registry_tags",
            ],
        ),
        (registry, ["_dockerhub_login_token"]),
        (upstream, ["apply_dependency_floors"]),
    ):
        for name in functions:
            monkeypatch.setattr(module, name, forbidden)
    monkeypatch.setattr("urllib.request.urlopen", forbidden)
    path = tmp_path / "production.json"

    def configure(route):
        data = json.loads((ROOT / "production.json").read_text())
        data["channels"] = {app: {"route": "legacy"} for app in policy.APPS}
        data["channels"][APP] = {"route": route}
        path.write_text(json.dumps(data))
        return path

    configure("hold")
    return configure


def options():
    return Namespace(
        manifest=MANIFEST,
        repo=APP,
        repo_path=None,
        all=False,
        publish=True,
        validation_only=False,
        publish_only=True,
        mode=["cleanup"],
        check_delete_scope=True,
        live_auth=True,
        component="aio",
        image=IMAGE,
        dry_run=False,
        write=True,
        create_pr=True,
        sha="a" * 40,
        force=True,
    )


@pytest.mark.parametrize("route", ["hold", "sealed", "invalid"])
@pytest.mark.parametrize(
    "cmd",
    [
        cli.cmd_registry_publish,
        cli.cmd_control_check,
        cli.cmd_registry_preflight,
        cli.cmd_upstream_monitor,
        cli.cmd_release_prepare,
        cli.cmd_release_publish,
        cli.cmd_release_publish_github_prereleases,
        cli.cmd_sync_catalog,
    ],
)
def test_live_writers_stop_before_effects(channel, route, cmd, capsys, monkeypatch):
    channel(route)
    monkeypatch.setattr(cli, "registry_publish_command", forbidden)
    assert cmd(options()) == 1
    assert "Legacy publication disabled" in capsys.readouterr().err


def test_held_upstream_reconciliation_and_proposal(channel):
    manifest = load_manifest(MANIFEST)
    assert cli._release_reconcile_upstream_actions(options(), manifest) == [
        {"repo": APP, "action": "skipped", "reason": "protected-release-channel"}
    ]
    change = SimpleNamespace(updates_available=True, strategy="pr", blocked=False)
    with pytest.raises(ValueError, match="disabled"):
        upstream.create_or_update_upstream_pr(
            manifest.repo(APP), [change], dry_run=False, post_check=False
        )


def test_preview_does_not_take_ownership(channel, monkeypatch, capsys):
    args = options()
    args.dry_run = True
    monkeypatch.setattr(
        cli,
        "registry_publish_command",
        lambda *a, **k: ["docker", "buildx", "--tag", IMAGE + ":latest"],
    )
    assert cli.cmd_registry_publish(args) == 0
    assert IMAGE + ":latest" in capsys.readouterr().out
    assert registry.delete_dockerhub_tags(
        image=IMAGE,
        tags=["latest"],
        username="",
        token="",
        dry_run=True,
    ) == [{"tag": "latest", "state": "would-delete"}]


def alias():
    repo = load_manifest(MANIFEST).repo(APP)
    return replace(
        repo,
        name="another",
        raw={
            **repo.raw,
            "github_repo": "example/another",
            "image_name": "example/another",
        },
    )


@pytest.mark.parametrize(
    "ref",
    [
        IMAGE + ":latest",
        "docker.io/" + IMAGE + ":v1",
        "index.docker.io/" + IMAGE,
        "registry-1.docker.io/" + IMAGE,
        "ghcr.io/wgross19/honcho-aio:sha-123",
    ],
)
def test_force_with_indirect_command_target(channel, monkeypatch, ref, capsys):
    repo = alias()
    policy.require_legacy_writer(repo)
    monkeypatch.setattr(cli, "_repo_for_identifier", lambda *a: repo)
    monkeypatch.setattr(
        cli,
        "registry_publish_command",
        lambda *a, **k: ["docker", "buildx", "--tag", "example/another", "--tag", ref],
    )
    assert cli.cmd_registry_publish(options()) == 1
    assert "disabled" in capsys.readouterr().err


@pytest.mark.parametrize(
    "field,value",
    [
        ("github_repo", "WGROSS19/Honcho-aio"),
        ("image_name", IMAGE),
    ],
)
def test_repo_alias_still_protected(channel, field, value):
    repo = alias()
    with pytest.raises(ValueError, match="disabled"):
        policy.require_legacy_writer(replace(repo, raw={**repo.raw, field: value}))


@pytest.mark.parametrize(
    "tag", ["latest", "v3.8.0-aio.1", "sha-abc", "notalpha", "alpha/../latest"]
)
@pytest.mark.parametrize("name", [APP, "aio-base"])
def test_legacy_cleanup_never_deletes_release_tags(channel, name, tag):
    channel("legacy")
    policy.require_cleanup("dub19", name, ["v1-alpha.1"])
    policy.require_cleanup(
        "dub19", name, ["aio-fleet-preflight-missing-" + "a" * 32], probe=True
    )
    auth = {
        "image": "docker.io/dub19/" + name,
        "username": "fixture",
        "token": "fixture",
    }
    with pytest.raises(ValueError, match="Only alpha"):
        registry.delete_dockerhub_tags(**auth, tags=["v1-alpha.1", tag])
    assert "Invalid cleanup probe" in registry.dockerhub_delete_scope_preflight_failure(
        **auth, probe_tag=tag
    )


def test_held_cleanup_refuses_even_alpha_and_probe(channel):
    auth = {"image": IMAGE, "username": "fixture", "token": "fixture"}
    with pytest.raises(ValueError, match="disabled"):
        registry.delete_dockerhub_tags(**auth, tags=["v1-alpha.1"])
    assert "disabled" in registry.dockerhub_delete_scope_preflight_failure(**auth)


def test_invalid_or_ambiguous_policy_denied(channel, tmp_path):
    path = channel("legacy")
    assert policy.legacy(APP)
    source = path.read_text()
    for body in (
        "[]",
        "{",
        source.replace('"schema": 1', '"schema": true'),
        source.replace('"schema": 1', '"schema": 0, "schema": 1'),
    ):
        path.write_text(body)
        with pytest.raises(ValueError):
            policy.legacy(APP)
    path.unlink()
    with pytest.raises(ValueError):
        policy.legacy(APP)
    path.symlink_to(ROOT / "production.json")
    with pytest.raises(ValueError):
        policy.legacy(APP)


def test_installed_worker_uses_the_exact_reviewed_git_object(
    channel, tmp_path, monkeypatch
):
    def git(*args):
        return subprocess.check_output(
            ["/usr/bin/git", "-C", str(tmp_path), *args],
            text=True,
        ).strip()

    git("init", "-q")
    git("remote", "add", "origin", "https://github.com/wgross19/aio-fleet.git")
    git("add", "production.json")
    git(
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=ci@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "Policy fixture",
    )
    env = {
        "GITHUB_WORKSPACE": str(tmp_path),
        "GITHUB_SHA": git("rev-parse", "HEAD"),
        "GITHUB_REPOSITORY": "wgross19/aio-fleet",
        "GITHUB_WORKFLOW_REF": "wgross19/aio-fleet/.github/workflows/control-plane.yml@refs/heads/main",
        "GITHUB_REF": "refs/heads/main",
        "RUNNER_ENVIRONMENT": "github-hosted",
    }
    monkeypatch.setattr(
        policy,
        "__file__",
        str(tmp_path / "site-packages/aio_fleet/publisher_policy.py"),
    )
    monkeypatch.chdir(tmp_path)
    channel("legacy")
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert policy.legacy("fastcrw-aio")
    assert not policy.legacy(APP)
    for key, value in env.items():
        monkeypatch.setenv(key, "b" * 40 if key == "GITHUB_SHA" else "untrusted")
        with pytest.raises(ValueError):
            policy.legacy("fastcrw-aio")
        monkeypatch.setenv(key, value)
    git("remote", "set-url", "origin", "https://github.com/example/other")
    with pytest.raises(ValueError):
        policy.legacy("fastcrw-aio")
