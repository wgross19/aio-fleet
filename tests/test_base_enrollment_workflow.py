"""Ensure an operator inspection never schedules a writer or receives credentials."""

import re
from pathlib import Path

import yaml

from aio_fleet import base_enrollment as enroll
from aio_fleet import release_gate as gate

ROOT = Path(__file__).resolve().parents[1]


def workflow():
    return yaml.safe_load((ROOT / gate.BASE_ENROLLMENT).read_text())


def test_recovery_requires_owner_inventory_and_separate_dispatches():
    doc = workflow()
    assert set(doc[True]) == {"workflow_dispatch"}
    inputs = doc[True]["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"operation", "owner_review", "expected_index"}
    assert inputs["operation"]["default"] == "inspect"
    assert inputs["operation"]["options"] == list(enroll.REVIEW)
    assert inputs["owner_review"]["options"] == list(enroll.REVIEW.values())
    assert enroll.REVIEW["version"] == "private-partial-fleet-only"
    assert inputs["owner_review"]["default"] == "none"
    assert "default" not in inputs["expected_index"]
    assert doc["run-name"] == (
        "Base ${{ inputs.operation }} / ${{ inputs.owner_review }} / "
        "${{ inputs.expected_index || 'inspect' }}"
    )
    assert doc["env"] == {
        "OPERATION": "${{ inputs.operation }}",
        "OWNER_REVIEW": "${{ inputs.owner_review }}",
        "EXPECTED_INDEX": "${{ inputs.expected_index }}",
        "PYTHONPATH": "src",
    }
    assert "secrets." not in str(doc)
    assert set(doc["jobs"]) == {"verify", "stage"}
    assert doc["permissions"] == {
        "contents": "read",
        "actions": "read",
        "packages": "read",
    }
    verify = doc["jobs"]["verify"]
    assert "permissions" not in verify and "environment" not in verify
    assert verify["if"] == (
        "github.repository == 'wgross19/aio-fleet' && github.ref == 'refs/heads/main' "
        "&& github.actor == 'wgross19' && github.run_attempt == 1"
    )
    stage = doc["jobs"]["stage"]
    assert stage["environment"] == "registry-publish"
    assert stage["permissions"] == {
        "contents": "read",
        "actions": "read",
        "packages": "write",
    }
    assert stage["needs"] == "verify"
    assert stage["if"] == (
        "needs.verify.result == 'success' && needs.verify.outputs.artifact != '' "
        "&& needs.verify.outputs.inventory != '' "
        "&& (inputs.operation == 'version' || inputs.operation == 'latest')"
    )
    ordinary = yaml.safe_load((ROOT / ".github/workflows/aio-base.yml").read_text())
    assert stage["concurrency"] == ordinary["jobs"]["publish-aio-base"]["concurrency"]


def test_writer_uses_only_the_verified_archive_and_rechecks_protection():
    jobs = workflow()["jobs"]
    prep, apply = jobs["verify"]["steps"], jobs["stage"]["steps"]
    rehearsal = yaml.safe_load(
        (ROOT / ".github/workflows/base-recovery.yml").read_text()
    )
    assert prep[:6] == rehearsal["jobs"]["recover"]["steps"][:6]
    assert prep[3]["run"] == "bash .github/scripts/public-container-reads.sh"
    assert prep[:3] == apply[:3]
    assert prep[0]["with"]["persist-credentials"] is False
    assert len(prep) == 8 and len(apply) == 5
    for step in prep + apply:
        assert "continue-on-error" not in step
        if "uses" in step:
            assert re.fullmatch(r"actions/[a-z-]+@[0-9a-f]{40}", step["uses"])
        else:
            assert "${{" not in step["run"]
    assert (
        prep[-1]["if"]
        == "inputs.operation == 'version' || inputs.operation == 'latest'"
    )
    assert prep[-1]["id"] == "recovery"
    assert prep[-1]["with"]["path"] == "${{ runner.temp }}/base/base.tar"
    assert prep[-1]["with"]["if-no-files-found"] == "error"
    assert prep[-2]["id"] == "preflight"
    assert jobs["verify"]["outputs"] == {
        "artifact": "${{ steps.recovery.outputs.artifact-id }}",
        "inventory": "${{ steps.preflight.outputs.inventory }}",
    }
    assert apply[-2]["uses"].startswith("actions/download-artifact@")
    assert apply[-2]["with"] == {
        "artifact-ids": "${{ needs.verify.outputs.artifact }}",
        "merge-multiple": True,
        "path": "${{ runner.temp }}/base",
    }
    for step, mode in ((prep[-2], "preflight"), (apply[-1], "apply")):
        assert (
            step["run"]
            == 'python -P -m aio_fleet.base_enrollment "$RUNNER_TEMP/base/base.tar"'
        )
        expected = {"GH_TOKEN": "${{ github.token }}", "STAGE": mode}
        if mode == "apply":
            expected["EXPECTED_INVENTORY"] = "${{ needs.verify.outputs.inventory }}"
        assert step["env"] == expected
    assert str(jobs).count("github.token") == 2
