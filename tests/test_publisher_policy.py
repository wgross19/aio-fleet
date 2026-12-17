from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from aio_fleet import publisher_policy as policy
from aio_fleet.control_plane import registry_publish_command
from aio_fleet.manifest import load_manifest
from aio_fleet.registry import RegistryTagSet

ROOT = Path(__file__).parents[1]


def test_app_boundary_matches_workflows():
    jobs = yaml.safe_load((ROOT / ".github/workflows/control-plane.yml").read_text())[
        "jobs"
    ]
    for name, value in (("manual", "inputs.repo"), ("poll", "matrix.target.repo")):
        job = jobs[name + "-registry-publish"]
        assert job["env"]["FLEET_EXPECTED_APP"] == "${{ " + value + " }}"
        steps = job["steps"]
        runs = [s.get("run", "") for s in steps]
        assert runs.index(
            "/usr/bin/python3 -I -B src/aio_fleet/publisher_policy.py"
        ) < [s["name"] for s in steps].index("Log in to Docker Hub")
    assert set(policy.APPS) == {"fastcrw-aio", "honcho-aio", "gbrain-aio"}


@pytest.mark.parametrize("name", policy.APPS)
@pytest.mark.parametrize("route", ["legacy", "hold", "sealed"])
def test_real_destinations(monkeypatch, name, route, publisher_routes):
    publisher_routes(route)
    repo = load_manifest(ROOT / "fleet.yml").repo(name)
    monkeypatch.setenv("FLEET_EXPECTED_APP", name)
    monkeypatch.setattr(
        "aio_fleet.control_plane.compute_registry_tags",
        lambda *a, **k: RegistryTagSet(
            ["dub19/" + name + ":latest"],
            ["ghcr.io/wgross19/" + name + ":latest"],
            "",
            "",
        ),
    )
    if route != "legacy":
        with pytest.raises(ValueError, match="Legacy publication disabled"):
            registry_publish_command(repo, sha="a" * 40)
        return
    command = registry_publish_command(repo, sha="a" * 40)
    assert command.count("--tag") == 2


@pytest.mark.parametrize(
    "fault",
    [
        "base",
        "unknown",
        "absent",
        "swapped",
        "extra",
        "invalid",
        "missing",
        "mismatch",
        "ghcr",
        "private",
        "component",
        "manifest",
        "github",
    ],
)
def test_reject_invalid_destination(monkeypatch, fault, publisher_routes):
    publisher_routes("legacy")
    name = "honcho-aio"
    repo = SimpleNamespace(
        name=name,
        image_name="dub19/" + name,
        github_repo="wgross19/" + name,
        raw={"public": True},
    )
    tags = RegistryTagSet(
        ["dub19/" + name + ":latest"], ["ghcr.io/wgross19/" + name + ":latest"], "", ""
    )
    monkeypatch.setenv(
        "GITHUB_WORKFLOW_REF",
        "wgross19/aio-fleet/.github/workflows/control-plane.yml@refs/heads/main",
    )
    monkeypatch.setenv(
        "FLEET_EXPECTED_APP",
        {
            "base": "aio-base",
            "unknown": "other",
            "absent": "",
            "swapped": "gbrain-aio",
        }.get(fault, name),
    )
    if fault == "extra":
        tags.dockerhub.append("dub19/other:latest")
    if fault == "invalid":
        tags.dockerhub[0] += ",dub19/other:latest"
    if fault == "missing":
        tags.ghcr.clear()
    if fault == "mismatch":
        tags.ghcr[0] += "-test"
    if fault == "ghcr":
        tags.ghcr[0] = "ghcr.io/wgross19/fastcrw-aio:latest"
    if fault == "private":
        repo.raw["public"] = False
    if fault == "manifest":
        repo.image_name = "dub19/gbrain-aio"
    if fault == "github":
        repo.github_repo = "other/honcho-aio"
    with pytest.raises(ValueError):
        policy.check_tags(repo, "extra" if fault == "component" else "aio", tags)
