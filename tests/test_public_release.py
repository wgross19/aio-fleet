from dataclasses import replace
from pathlib import Path

import pytest

from aio_fleet.checks import check_external_id
from aio_fleet.manifest import load_manifest
from aio_fleet.public_release import APP_TESTS, COMMON, decide

MANIFEST = load_manifest(Path(__file__).parents[1] / "fleet.yml")
SHA = "a" * 40


def complete(name="honcho-aio", *, dual=False):
    repo = MANIFEST.repo(name)
    if dual:
        repo = replace(
            repo, raw={**repo.raw, "publish_platforms": "linux/amd64,linux/arm64"}
        )
    c = {
        p: "sha256:" + str(i) * 64
        for i, p in enumerate(repo.get("publish_platforms").split(","))
    }

    def pr(base, head, merged, check_id):
        return {
            "base": base,
            "sha": head,
            "checked_sha": head,
            "verified_bot": True,
            "allowed_diff": True,
            "current_base": True,
            "status": "success",
            "issuer": 4643060,
            "merged_sha": merged,
            "merged_check_id": check_id,
            "merged_check_sha": merged,
            "merged_status": "success",
            "merged_issuer": 4643060,
            "merged_tree": "9" * 40,
            "merged_external_id": check_external_id(repo, sha=merged, event="push"),
        }

    version = "v1.2.3-aio.1"
    receipts = {
        p: {
            "source": SHA,
            "platform": p,
            "digest": d,
            "valid": True,
            "repo": repo.github_repo,
            "version": version,
            "tests": dict.fromkeys(COMMON | APP_TESTS[name], "passed"),
        }
        for p, d in c.items()
    }
    return repo, {
        "stable": True,
        "trusted_source": True,
        "upstream_sha": "b" * 40,
        "version": version,
        "source_pr": pr("1" * 40, "2" * 40, "3" * 40, 11),
        "release_pr": pr("3" * 40, "4" * 40, SHA, 12),
        "main_sha": SHA,
        "merged_check_sha": SHA,
        "source_chain_verified": True,
        "documentation": True,
        "release_notes": True,
        "xml_help": True,
        "saved_settings_compatible": True,
        "catalog_preflight": True,
        "candidate": c,
        "receipts": receipts,
        "dockerhub": c.copy(),
        "ghcr": c.copy(),
        "stable_tags": {"dockerhub": c, "ghcr": c},
        "published_smoke": "verified",
        "github_release": "verified",
        "catalog_merge": "verified",
        "ca_feed": "verified",
    }


@pytest.mark.parametrize("name", list(APP_TESTS))
def test_success_and_dedupe(name):
    repo, s = complete(name)
    d = decide(repo, s)
    assert d.notification == "passed"
    assert decide(repo, dict(s, delivered_key=d.key)).action == "done"


@pytest.mark.parametrize(
    "field,expected",
    [
        ("source_pr", "prepare_source_pr"),
        ("release_pr", "prepare_release_pr"),
        ("candidate", "build_candidate"),
        ("dockerhub", "stage_dockerhub"),
        ("ghcr", "stage_ghcr"),
        ("stable_tags", "promote"),
        ("ca_feed", "ca_feed"),
        ("published_smoke", "published_smoke"),
        ("catalog_merge", "catalog_merge"),
        ("github_release", "github_release"),
    ],
)
def test_next_action(field, expected):
    repo, s = complete()
    del s[field]
    d = decide(repo, s)
    assert d.action == expected and not d.notification


@pytest.mark.parametrize("phase", ["source_pr", "release_pr"])
@pytest.mark.parametrize(
    "field,value",
    [
        ("issuer", 1),
        ("checked_sha", "f" * 40),
        ("allowed_diff", False),
        ("current_base", False),
        ("verified_bot", False),
        ("status", "failure"),
    ],
)
def test_block_unverified_merge(phase, field, value):
    repo, s = complete()
    s[phase][field] = value
    assert decide(repo, s).notification == "issue"


@pytest.mark.parametrize("phase", ["source_pr", "release_pr"])
def test_automatic_merge_after_checks(phase):
    repo, s = complete()
    del s[phase]["merged_sha"]
    assert decide(repo, s).action == "merge_" + phase
    s[phase]["status"] = "queued"
    assert decide(repo, s).action == "wait"


@pytest.mark.parametrize(
    "field,value",
    [
        ("main_sha", "c" * 40),
        ("issue", "timeout"),
        ("ghcr", {}),
        ("stable_tags", {}),
        ("xml_help", False),
        ("documentation", False),
        ("release_notes", False),
        ("saved_settings_compatible", False),
        ("catalog_preflight", False),
        ("ca_feed", "mismatch"),
        ("github_release", "failed"),
        ("trusted_source", False),
        ("candidate", {}),
        ("published_smoke", "failed"),
        ("merged_check_sha", None),
    ],
)
def test_terminal_issue_once(field, value):
    repo, s = complete()
    s[field] = value
    d = decide(repo, s)
    assert d.notification == "issue"
    assert not decide(repo, dict(s, delivered_key=d.key)).notification


@pytest.mark.parametrize(
    "field,value",
    [
        ("source", "f" * 40),
        ("digest", "sha256:" + "d" * 64),
        ("platform", "linux/amd64"),
        ("version", "v0.0.1-aio.1"),
        ("valid", False),
        ("repo", "other/repo"),
    ],
)
def test_bound_evidence(field, value):
    repo, s = complete(dual=True)
    s["receipts"]["linux/arm64"][field] = value
    assert decide(repo, s).notification == "issue"


@pytest.mark.parametrize("result", ["skipped", "failed", None])
def test_data_survives_upgrade(result):
    repo, s = complete(dual=True)
    s["receipts"]["linux/arm64"]["tests"]["read_after_restart"] = result
    assert decide(repo, s).notification == "issue"


def test_waits_silently_and_retires_superseded():
    repo, s = complete(dual=True)
    for k, v in [
        ("ca_feed", "pending"),
        ("retry_at", "later"),
        ("stable", False),
        ("superseded", True),
    ]:
        assert not decide(repo, dict(s, **{k: v})).notification
    del s["receipts"]["linux/arm64"]
    assert decide(repo, s).action == "qualify"


@pytest.mark.parametrize("phase", ["source_pr", "release_pr"])
@pytest.mark.parametrize(
    "field,value",
    [
        ("merged_check_id", True),
        ("merged_tree", None),
        ("merged_check_sha", "e" * 40),
        ("merged_issuer", 123),
        ("merged_status", "skipped"),
        ("merged_external_id", "stale"),
    ],
)
def test_post_merge_gate(phase, field, value):
    repo, s = complete()
    s[phase][field] = value
    assert decide(repo, s).notification == "issue"


def test_release_must_build_on_source():
    repo, s = complete()
    s["release_pr"]["base"] = "f" * 40
    assert decide(repo, s).notification == "issue"
