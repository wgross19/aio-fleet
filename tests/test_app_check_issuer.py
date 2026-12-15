"""Prevent a stale fleet App ID from making all application PRs unmergeable."""

from pathlib import Path

import yaml


def test_live_app_gate_uses_the_verified_fleet_check_producer():
    root = Path(__file__).resolve().parents[1]
    policy = yaml.safe_load((root / "infra/github/github-policy.yml").read_text())
    for name in ("gbrain-aio", "honcho-aio", "fastcrw-aio"):
        app = policy["repositories"][name]
        assert "aio-fleet / required" in app["required_checks"]
        assert app["required_check_app_id"] == 4643060, name


def test_producer_matches_policy_examples_and_release_collector():
    from aio_fleet.source_evidence import ISSUER

    root = Path(__file__).resolve().parents[1]
    assert ISSUER == 4643060
    for path in ("docs/required-checks.md", "infra/github/README.md"):
        assert f"`{ISSUER}`" in (root / path).read_text()
    example = (root / "infra/github/repos.tfvars.example").read_text()
    values = {
        line.split("=")[1].strip()
        for line in example.splitlines()
        if line.strip().startswith("required_check_app_id =")
    }
    assert values == {str(ISSUER)}
