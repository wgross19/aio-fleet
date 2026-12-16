"""Bind independent DockerMan, recovery and workload evidence to the native build.

An operator or a separate test service signs only completed observations.
The allowed public key is reviewed on protected Fleet main. No signing key
is generated or loaded by the release jobs.
"""

import argparse
import base64
import hashlib
import json
import re
import subprocess
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import yaml

from aio_fleet.evidence_store import _canonical
from aio_fleet.hosted_receipts import (
    collect,
    observe,
    platform_names,
    replay_native,
    requirements,
)
from aio_fleet.promotion import Hold
from aio_fleet.public_release import APP_TESTS, COMMON, DIGEST, SHA, decide
from aio_fleet.qualified_transfer import digest
from aio_fleet.release_build import WORKFLOW
from aio_fleet.sealed_transfer import _unique

PRINCIPAL = "fleet-qualification"
NAMESPACE = "aio-fleet-release-v1"
NATIVE = {
    "first_install",
    "restart",
    "service",
    "provenance",
    "sbom",
    "doctor",
    "diagnostic_redaction",
    "resource_limits",
    "image_identity",
}
CASES = {"saved_settings", "historical_templates", "upgrade_matrix"}
IMAGE_CASES = {
    "fastcrw-aio": {"render", "search", "auth"},
    "honcho-aio": {
        "read_previous",
        "write_new",
        "read_after_restart",
        "restore",
        "backup",
        "credentials",
        "derivation",
        "embedding_width",
        "api_access",
    },
    "gbrain-aio": {
        "read_previous",
        "write_new",
        "read_after_restart",
        "restore",
        "backup",
        "credentials",
        "https",
        "mcp_retrieval",
    },
}


def check_key(key):
    if not isinstance(key, str) or not re.fullmatch(
        r"ssh-ed25519 [A-Za-z0-9+/]{68}", key
    ):
        raise Hold("Missing reviewed Ed25519 attestor")
    raw = base64.b64decode(key.split()[1], validate=True)
    if (
        not raw.startswith(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20")
        or len(raw) != 51
    ):
        raise Hold("Invalid attestor encoding")
    return "SHA256:" + base64.b64encode(hashlib.sha256(raw).digest()).decode().rstrip(
        "="
    )


def signed(key, doc, signature, namespace=NAMESPACE):
    fingerprint = check_key(key)
    if (
        not isinstance(signature, str)
        or len(signature) > 4096
        or not signature.isascii()
        or not signature.startswith("-----BEGIN SSH SIGNATURE-----\n")
        or not signature.endswith("-----END SSH SIGNATURE-----\n")
    ):
        raise Hold("Missing independent signature")
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        trusted = folder / "trusted"
        trusted.write_text(PRINCIPAL + " " + key + "\n")
        sig = folder / "proof.sig"
        sig.write_text(signature)
        result = subprocess.run(
            [
                "/usr/bin/ssh-keygen",
                "-Y",
                "verify",
                "-f",
                str(trusted),
                "-I",
                PRINCIPAL,
                "-n",
                namespace,
                "-s",
                str(sig),
            ],
            input=_canonical(doc),
            capture_output=True,
            timeout=12,
            check=False,
            env={"PATH": "/usr/bin:/bin"},
        )
        if result.returncode:
            raise Hold("Invalid independent signature")
    return fingerprint


def challenge(repo, source, build):
    """The empty form cannot provide any positive evidence."""
    state = source["state"]
    history = source["history"]
    if (
        decide(repo, state).action != "build_candidate"
        or build["repo"] != repo.github_repo
        or build["version"] != state["version"]
        or build["source"] != state["main_sha"]
        or not re.fullmatch(r"[a-f0-9]{64}", build["reservation"])
        or build["identity"]["path"] != WORKFLOW
        or str(build["identity"]["id"]) != build["build_run"]
        or not DIGEST.fullmatch(build["index"])
        or sorted(build["platforms"]) != platform_names(repo)
        or not 2 <= len(history) <= 3
        or not all(
            sorted(row) == platform_names(repo)
            and all(DIGEST.fullmatch(pin) for pin in row.values())
            for row in history.values()
        )
    ):
        raise Hold("Field evidence needs an approved source and exact image history")
    templates = yaml.safe_load(Path("tests/fixtures/catalog-history.yml").read_bytes())[
        repo.name
    ]["history"]
    revs = sorted(rev for group in templates for rev in group["revisions"])
    if (
        not revs
        or len(set(revs)) != len(revs)
        or any(not SHA.fullmatch(rev) for rev in revs)
    ):
        raise Hold("Unverified saved-template history")
    matrix = {}
    for platform, subject in build["platforms"].items():
        if not DIGEST.fullmatch(subject):
            raise Hold("Invalid platform subject")
        matrix[platform] = {
            "subject": subject,
            "upgrades": {
                tag: {
                    "from": h[platform],
                    "upgrade": None,
                    "rollback": None,
                    "receipt": None,
                }
                for tag, h in history.items()
            },
            "workload": {
                "records": None,
                "concurrency": None,
                "requests": None,
                "errors": None,
                "peak_bytes": None,
                "growth_bytes": None,
                "receipt": None,
            },
        }
        if repo.name != "fastcrw-aio":
            matrix[platform]["stateful"] = {
                "interrupted_migration": None,
                "restored_credentials": None,
                "provider_request": None,
                "verified_data": None,
                "receipt": None,
            }
    return {
        "purpose": NAMESPACE,
        "reservation": build["reservation"],
        "repo": repo.github_repo,
        "version": build["version"],
        "source": state["main_sha"],
        "index": build["index"],
        "build_run": build["build_run"],
        "evidence": digest(_canonical(build)),
        "origin": digest(_canonical(source)),
        "platforms": matrix,
        "measured_at": None,
        "docker_man": {
            "unraid": None,
            "current": None,
            "saved": {rev: None for rev in revs},
            "receipt": None,
        },
    }


def _outcome(data, fields):
    if any(data.get(k) != "passed" for k in fields) or not DIGEST.fullmatch(
        str(data.get("receipt"))
    ):
        raise Hold("Independent test failed, skipped or missing its receipt")


def _same(template, actual):
    if isinstance(template, dict):
        if not isinstance(actual, dict) or template.keys() != actual.keys():
            raise Hold("Unexpected or missing field evidence")
        for k, v in template.items():
            _same(v, actual[k])
    elif template is not None and template != actual:
        raise Hold("Field evidence belongs to another release")


def verify(repo, source, build, signed_doc, key, now):
    expected = challenge(repo, source, build)
    if set(signed_doc) != {"document", "signature"}:
        raise Hold("Missing field attestation")
    doc = signed_doc["document"]
    _same(expected, doc)
    fingerprint = signed(key, doc, signed_doc["signature"])
    when = datetime.fromisoformat(doc["measured_at"])
    completed = datetime.fromisoformat(build["identity"]["completed"])
    if (
        not now.tzinfo
        or not when.tzinfo
        or not completed.tzinfo
        or not completed <= when <= now
        or now - when > timedelta(hours=72)
    ):
        raise Hold("Stale or premature field evidence")
    host = doc["docker_man"]
    _outcome(host, ["current"])
    if not re.fullmatch(r"[0-9]+\.[0-9]+(?:\.[0-9]+)?", host["unraid"]) or any(
        v != "passed" for v in host["saved"].values()
    ):
        raise Hold("Incomplete Unraid upgrade matrix")
    receipts = {}
    for platform, row in doc["platforms"].items():
        tests = CASES | NATIVE | IMAGE_CASES[repo.name]
        for check in row["upgrades"].values():
            _outcome(check, ["upgrade", "rollback"])
        workload = row["workload"]
        _outcome(workload, [])
        if (
            any(
                type(v) is not int or v < 0
                for k, v in workload.items()
                if k != "receipt"
            )
            or min(workload["peak_bytes"], workload["records"]) < 1
            or workload["requests"] < workload["concurrency"]
            or workload["concurrency"] < 2
            or workload["errors"]
        ):
            raise Hold("Unverified representative workload")
        if repo.name != "fastcrw-aio":
            _outcome(
                row["stateful"],
                [
                    "interrupted_migration",
                    "restored_credentials",
                    "provider_request",
                    "verified_data",
                ],
            )
            tests = tests | {"interrupted_migration"}
        if tests != COMMON | APP_TESTS[repo.name]:
            raise Hold("Qualification policy changed")
        receipts[platform] = {
            "repo": repo.github_repo,
            "source": build["source"],
            "version": build["version"],
            "digest": row["subject"],
            "platform": platform,
            "valid": True,
            "tests": dict.fromkeys(sorted(tests), "passed"),
            "attestor": fingerprint,
            "evidence": digest(_canonical(signed_doc)),
        }
    result = {**source["state"], "receipts": receipts, "candidate": build["platforms"]}
    if decide(repo, result).action != "stage_dockerhub":
        raise Hold("Release is not fully qualified")
    return result


def inspect_run(store, repo, source, key, run, fleet):
    state = source["state"]
    jobs, artifacts = requirements(run, {repo.name: platform_names(repo)})
    observed = observe(run, WORKFLOW, fleet, jobs, artifacts)
    release = {
        "reservation": key,
        "source": state["main_sha"],
        "version": state["version"],
    }
    build, objects = collect(store, repo, release, run, observed)
    if observed != observe(run, WORKFLOW, fleet, jobs, artifacts):
        raise Hold("Build evidence changed during collection")
    return build, objects


def seal(store, repo, source, build, objects, attestation, attestor, now):
    """Called only after inspect_run has independently verified the whole run."""
    state = verify(repo, source, build, attestation, attestor, now)
    envelope = {
        "repo": repo.github_repo,
        "scope": "production",
        "reservation": build["reservation"],
        "qualification": state,
        "index": build["index"],
        "size": build["size"],
        "previous": source["previous"],
        "build_run": build["build_run"],
    }
    proof = {
        **build,
        # The signed origin digest authenticates this public ledger snapshot.
        # Recovery must be possible while GitHub is unavailable.
        "approved_source": source,
        "attestation": attestation,
        "measured_at": attestation["document"]["measured_at"],
    }
    return (
        store.receipt(envelope),
        store.receipt(proof),
        [*objects, *build["artifacts"].values()],
    )


def retained_build(proof):
    return {
        k: v
        for k, v in proof.items()
        if k not in {"attestation", "measured_at", "approved_source"}
    }


def recheck(repo, source, envelope, proof, attestor):
    """After artifact expiry, trust only the exact pinned proof originally sealed."""
    build = retained_build(proof)
    if (
        _canonical(proof["approved_source"]) != _canonical(source)
        or proof["measured_at"] != proof["attestation"]["document"]["measured_at"]
    ):
        raise Hold("Archived source or observation time changed")
    state = verify(
        repo,
        source,
        build,
        proof["attestation"],
        attestor,
        datetime.fromisoformat(proof["measured_at"]),
    )
    if (
        _canonical(state) != _canonical(envelope["qualification"])
        or source["previous"] != envelope["previous"]
        or build["index"] != envelope["index"]
        or build["size"] != envelope["size"]
        or build["reservation"] != envelope["reservation"]
    ):
        raise Hold("Archived field evidence differs from release")
    return state


def verify_retained(store, repo, envelope, proof, attestor):
    """Authenticate the original claims and rebuild the proof without network I/O."""
    source = proof["approved_source"]
    # Authenticate the artifact pins with the independent key before using
    # archived Actions metadata to select files.
    state = recheck(repo, source, envelope, proof, attestor)
    build = retained_build(proof)
    reconstructed, objects = replay_native(store, repo, build)
    if _canonical(reconstructed) != _canonical(build):
        raise Hold("Reconstructed native evidence differs from signed measurements")
    return {
        "attestor": check_key(attestor),
        "source": state["main_sha"],
        "build": build["build_run"],
        "objects": len(objects),
        "artifacts": len(build["artifacts"]),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Canonicalize or package a signed qualification record without a signing key."
    )
    parser.add_argument("input", type=Path)
    parser.add_argument("--signature", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    data = json.loads(args.input.read_bytes(), object_pairs_hook=_unique)
    if args.signature:
        data = {"document": data, "signature": args.signature.read_text()}
    with args.output.open("xb") as f:
        f.write(_canonical(data))
