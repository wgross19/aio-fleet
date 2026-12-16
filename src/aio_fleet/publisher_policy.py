"""Reviewed public app identities, independent of mutable app or manifest input."""

import json
import os
import re
from pathlib import Path

APPS = ("fastcrw-aio", "gbrain-aio", "honcho-aio")


def destinations(name):
    if name not in APPS:
        raise ValueError("Unexpected Fleet application")
    return f"dub19/{name}", f"ghcr.io/wgross19/{name}"


def legacy(name):
    """Always read from the Fleet checkout before starting the old publisher."""
    destinations(name)
    path = Path(__file__).resolve().parents[2] / "production.json"
    data = json.loads(path.read_text())
    if data["schema"] != 1 or set(data["channels"]) != set(APPS):
        raise ValueError("Invalid Fleet channel policy")
    return data["channels"][name] == {"route": "legacy"}


def require_legacy(name):
    if not legacy(name):
        raise ValueError("Legacy publication disabled for this channel")


def check_tags(repo, component, tags):
    expected = os.getenv("FLEET_EXPECTED_APP")
    if not expected and not os.getenv("GITHUB_WORKFLOW_REF", "").startswith(
        "wgross19/aio-fleet/.github/workflows/control-plane.yml@"
    ):
        return
    docker, github = destinations(expected)
    require_legacy(expected)
    if (
        repo.name != expected
        or repo.github_repo != "wgross19/" + expected
        or repo.image_name != docker
        or repo.raw.get("public") is not True
        or component != "aio"
        or not tags.dockerhub
        or not tags.ghcr
    ):
        raise ValueError("Unapproved protected publisher target")
    for group, base in ((tags.dockerhub, docker), (tags.ghcr, github)):
        for ref in group:
            if not re.fullmatch(
                re.escape(base) + r":[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}", ref
            ):
                raise ValueError("Unapproved protected image reference")
    if [ref.split(":")[1] for ref in tags.dockerhub] != [
        ref.split(":")[1] for ref in tags.ghcr
    ]:
        raise ValueError("Different registry tag sets")


if __name__ == "__main__":
    require_legacy(os.environ["FLEET_EXPECTED_APP"])
