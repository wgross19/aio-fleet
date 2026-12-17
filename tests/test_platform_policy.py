"""Candidate platforms and preserved public history are distinct contracts."""

from copy import deepcopy
from pathlib import Path

import pytest
import yaml
from test_public_release import complete

from aio_fleet import candidate_rehearsal, smoke
from aio_fleet.app_manifest import app_manifest_from_repo
from aio_fleet.channel_audit import DUAL_HISTORY, history_platforms
from aio_fleet.hosted_receipts import platform_names, requirements
from aio_fleet.manifest import (
    AMD64,
    DUAL,
    ManifestError,
    load_manifest,
    validate_manifest,
)
from aio_fleet.public_release import decide
from aio_fleet.release_build import TRIAL, plan

ARM64 = "linux/arm64"


def test_default_targets_and_exported_contracts():
    manifest = load_manifest()
    assert manifest.defaults["publish_platforms"] == AMD64
    assert set(manifest.repos) == set(TRIAL)
    for repo in manifest.repos.values():
        assert platform_names(repo) == [AMD64]
        assert repo.component_platforms({}) == AMD64
        exported = app_manifest_from_repo(repo)
        expected = AMD64 if repo.name == "fastcrw-aio" else DUAL
        assert exported["image"]["publish_platforms"] == expected
        jobs, artifacts = requirements(42, {repo.name: platform_names(repo)})
        assert len(jobs) == 3 and len(artifacts) == 2
        assert not any("arm64" in name for name in [*jobs, *artifacts])
    assert not smoke.smoke_targets(manifest, arch="arm64")
    assert smoke.smoke_matrix(manifest) == {
        "include": [{"arch": "amd64", "runner": "ubuntu-24.04"}]
    }
    assert {row["app"] for row in plan("trial", "")["include"]} == set(TRIAL)
    for workflow, job in [("baselines", "baseline"), ("smoke-test", "smoke")]:
        path = Path(".github/workflows") / f"{workflow}.yml"
        jobs = yaml.safe_load(path.read_text())["jobs"]
        assert jobs[job]["needs"] == "plan"
        assert "needs.plan.outputs.matrix" in jobs[job]["strategy"]["matrix"]
        if job == "smoke":
            guard = jobs["plan"]["steps"][0]
            assert "workflow_dispatch" in guard["if"]
            assert "default_branch" in guard["env"]["EXPECTED_REF"]
            assert "exit 1" in guard["run"]


@pytest.mark.parametrize("arch", ["arm64", "amd64"])
def test_explicit_smoke_without_enabled_targets_fails(monkeypatch, arch):
    manifest = load_manifest()
    if arch == "amd64":
        for entry in manifest.raw["repos"].values():
            entry["smoke_test"] = {"enabled": False}
        with pytest.raises(ValueError, match="No enabled smoke targets"):
            smoke.smoke_matrix(manifest)
    monkeypatch.setattr(smoke, "load_manifest", lambda path: manifest)
    with pytest.raises(ValueError, match="No enabled smoke targets"):
        smoke.smoke_published_images(manifest_path=Path("fleet.yml"), arch=arch)


def test_dual_platform_default_cannot_enable_an_app():
    manifest = load_manifest()
    manifest.raw["defaults"]["publish_platforms"] = DUAL
    with pytest.raises(ManifestError, match="Fleet default"):
        validate_manifest(manifest)
    with pytest.raises(ManifestError, match="Fleet default"):
        platform_names(manifest.repo("honcho-aio"))


@pytest.mark.parametrize("app", ["honcho-aio", "gbrain-aio"])
def test_opt_in_is_per_app_and_native(monkeypatch, app):
    manifest = load_manifest()
    entry = manifest.raw["repos"][app]
    del entry["supported_platforms"]
    image = app_manifest_from_repo(manifest.repo(app))["image"]
    assert image["publish_platforms"] == AMD64
    entry["publish_platforms"] = DUAL
    validate_manifest(manifest)
    monkeypatch.setattr(candidate_rehearsal, "load_manifest", lambda: manifest)
    rows = plan("trial", "")["include"]
    assert len(rows) == 4
    assert [(r["app"], r["runner"]) for r in rows if r["arch"] == "arm64"] == [
        (app, "ubuntu-24.04-arm")
    ]
    assert [r["arch"] for r in smoke.smoke_matrix(manifest)["include"]] == [
        "amd64",
        "arm64",
    ]
    jobs, artifacts = requirements(42, {app: platform_names(manifest.repo(app))})
    assert len(jobs) == 5 and len(artifacts) == 4
    assert jobs[f"Qualify {app} arm64"][0] == "ubuntu-24.04-arm"
    default, state = complete(app)
    dual, both = complete(app, dual=True)
    assert decide(default, state).notification == "passed"
    assert decide(dual, both).notification == "passed"
    for mismatch in (decide(default, both), decide(dual, state)):
        assert mismatch.notification == "issue"
        assert mismatch.reason == "candidate platform mismatch"
    for tag in DUAL_HISTORY[app]:
        assert history_platforms(default, tag) == [AMD64, ARM64]
        assert history_platforms(dual, tag) == [AMD64, ARM64]


@pytest.mark.parametrize(
    "value",
    [
        "",
        None,
        ARM64,
        AMD64 + "," + AMD64,
        "linux/386",
        "linux/amd64, linux/arm64",
        [AMD64],
    ],
)
def test_malformed_and_non_native_publication_is_blocked(value):
    manifest = load_manifest()
    manifest.raw["repos"]["honcho-aio"]["publish_platforms"] = value
    with pytest.raises(ManifestError):
        validate_manifest(manifest)


def test_no_component_or_capability_escalation():
    manifest = load_manifest()
    del manifest.raw["defaults"]["publish_platforms"]
    repo = manifest.repo("honcho-aio")
    assert repo.get("publish_platforms") == repo.publish_platforms == AMD64
    with pytest.raises(ManifestError):
        repo.component_platforms({"publish_platforms": DUAL})
    for name in ["fastcrw-aio", "honcho-aio"]:
        changed = deepcopy(manifest)
        changed.raw["repos"][name].update(
            publish_platforms=DUAL, supported_platforms=AMD64
        )
        with pytest.raises(ManifestError):
            validate_manifest(changed)
