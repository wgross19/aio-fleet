"""Read-only policy evaluator for public CA releases.

Inputs are observations from trusted collectors, never a PR or app-provided plan.
Actions are proposals. This module grants no permissions and performs no writes.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from aio_fleet.checks import check_external_id
from aio_fleet.manifest import RepoConfig, load_manifest

SHA = re.compile(r"[a-f0-9]{40}")
DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
VERSION = re.compile(r"v?\d+(?:\.\d+)+-aio\.[1-9]\d*")
COMMON = {
    "first_install",
    "restart",
    "service",
    "provenance",
    "sbom",
    "saved_settings",
    "historical_templates",
    "upgrade_matrix",
    "doctor",
    "diagnostic_redaction",
    "resource_limits",
    "image_identity",
}
STATEFUL = {
    "read_previous",
    "write_new",
    "read_after_restart",
    "restore",
    "backup",
    "credentials",
    "interrupted_migration",
}
APP_TESTS = {
    "fastcrw-aio": {"render", "search", "auth", "saved_settings"},
    "gbrain-aio": STATEFUL | {"https", "mcp_retrieval"},
    "honcho-aio": STATEFUL | {"derivation", "embedding_width", "api_access"},
}


@dataclass(frozen=True)
class Decision:
    action: str
    reason: str
    notification: str = ""
    key: str = ""


def receipt_problem(receipt, repository, sha, version, platform, digest, extra):
    """Compare a platform receipt with independently supplied expectations."""
    if not isinstance(receipt, dict) or not isinstance(receipt.get("tests"), dict):
        return "malformed receipt"
    if (
        receipt.get("source") != sha
        or receipt.get("digest") != digest
        or receipt.get("platform") != platform
        or receipt.get("valid") is not True
        or receipt.get("version") != version
        or receipt.get("repo") != repository
    ):
        return "receipt identity or validity"
    if any(receipt.get("tests", {}).get(t) != "passed" for t in COMMON | extra):
        return "required test missing, skipped or failed"
    return None


def decide(repo: RepoConfig, state: dict) -> Decision:
    """Advance at most one step. Missing evidence cannot produce a pass."""
    identity = [repo.github_repo, state.get("upstream_sha"), state.get("version")]
    key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()

    def end(reason: str, result: str = "issue") -> Decision:
        if state.get("delivered_key") == key:
            return Decision("done", "notification already delivered", key=key)
        return Decision("report", reason, result, key)

    if (
        repo.name not in APP_TESTS
        or repo.raw.get("public") is not True
        or repo.raw.get("catalog_published") is not True
    ):
        return Decision("exclude", "outside enrolled public apps")
    if state.get("superseded") is True:
        return Decision("retire", "newer candidate")
    if state.get("stable") is not True:
        return Decision("exclude", "stable releases only")
    if not SHA.fullmatch(str(state.get("upstream_sha"))) or not VERSION.fullmatch(
        str(state.get("version"))
    ):
        return end("unresolved source or version")
    if state.get("issue"):
        return end("failed gate or exhausted retry budget")
    if state.get("retry_at"):
        return Decision("wait", "retry scheduled")
    if state.get("trusted_source") is not True:
        return end("unverified upstream identity")
    for phase in ("source_pr", "release_pr"):
        pr = state.get(phase)
        if pr is None:
            return Decision("prepare_" + phase, "generate signed changes")
        if not isinstance(pr, dict) or not SHA.fullmatch(str(pr.get("sha"))):
            return end(phase + " identity missing")
        if not all(
            pr.get(k) is True for k in ("verified_bot", "allowed_diff", "current_base")
        ):
            return end(phase + " provenance or scope")
        if phase == "release_pr" and pr.get("base") != state["source_pr"]["merged_sha"]:
            return end("release PR does not build on the verified source merge")
        if pr.get("status") in ("queued", "in_progress"):
            return Decision("wait", phase + " checks pending")
        if (
            pr.get("status") != "success"
            or pr.get("issuer") != 4643060
            or pr.get("checked_sha") != pr["sha"]
        ):
            return end(phase + " unverified checks")
        if not pr.get("merged_sha"):
            return Decision("merge_" + phase, "exact head only")
        if not SHA.fullmatch(str(pr["merged_sha"])):
            return end(phase + " merge identity")
        merged = pr["merged_sha"]
        if (
            merged in (pr["sha"], pr.get("base"))
            or not SHA.fullmatch(str(pr.get("merged_tree")))
            or pr.get("merged_check_sha") != merged
            or pr.get("merged_issuer") != 4643060
            or pr.get("merged_status") != "success"
            or type(pr.get("merged_check_id")) is not int
            or pr["merged_check_id"] <= 0
            or pr.get("merged_external_id")
            != check_external_id(repo, sha=merged, event="push")
        ):
            return end(phase + " unverified merged commit")
    sha = state["release_pr"]["merged_sha"]
    if sha != state.get("main_sha") or state.get("merged_check_sha") != sha:
        return end("release commit stale or unvalidated")
    if not all(
        state.get(k) is True
        for k in (
            "release_notes",
            "xml_help",
            "documentation",
            "saved_settings_compatible",
            "catalog_preflight",
            "source_chain_verified",
        )
    ):
        return end("release metadata or upgrade contract incomplete")
    platforms = set(repo.publish_platforms.split(","))
    candidate = state.get("candidate")
    if candidate is None:
        return Decision("build_candidate", "private build only")
    if not isinstance(candidate, dict) or set(candidate) != platforms or not platforms:
        return end("candidate platform mismatch")
    for platform, digest in candidate.items():
        if not DIGEST.fullmatch(str(digest)):
            return end("invalid platform digest")
        receipt = state.get("receipts", {}).get(platform)
        if receipt is None:
            return Decision("qualify", platform)
        problem = receipt_problem(
            receipt,
            repo.github_repo,
            sha,
            state["version"],
            platform,
            digest,
            APP_TESTS[repo.name],
        )
        if problem:
            return end(problem)
    for registry in ("dockerhub", "ghcr"):
        actual = state.get(registry)
        if actual is None:
            return Decision(
                "stage_" + registry, "copy verified manifests without rebuild"
            )
        if actual != candidate:
            return end(registry + " digest mismatch")
    if state.get("stable_tags") is None:
        return Decision(
            "promote", "serialize both destinations and recheck current main"
        )
    if state["stable_tags"] != {"dockerhub": candidate, "ghcr": candidate}:
        return end("partial or divergent promotion")
    for phase in ("published_smoke", "github_release", "catalog_merge", "ca_feed"):
        result = state.get(phase)
        if result is None:
            return Decision(phase, "check before writing and verify afterwards")
        if result == "pending":
            return Decision("wait", phase + " pending")
        if result != "verified":
            return end(phase + " did not verify")
    return end("release and CA entry verified", "passed")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo")
    parser.add_argument("snapshot", type=Path)
    args = parser.parse_args()
    app = load_manifest(Path("fleet.yml")).repo(args.repo)
    result = decide(app, json.loads(args.snapshot.read_text()))
    print(json.dumps(asdict(result), indent=2))
    raise SystemExit(1 if result.notification == "issue" else 0)
