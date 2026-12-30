"""Bind independent DockerMan, recovery and workload evidence to the native build.

The publisher uses measurements with a protected GitHub review. The optional
GBrain replay requires a separate verifier and mode-specific evidence.
"""

import base64
import hashlib
import re
import subprocess
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import yaml

from aio_fleet import docker_manager as manager
from aio_fleet.channel_audit import history_platforms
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

# infra/runtime/honcho-history.py reproduces a wrong-architecture s6 failure.
# Pin both native manifests. An arbitrary failed boot never selects recovery.
HONCHO_FAILED = "v3.3.0-aio.1"
HONCHO_SEED = "v3.3.0-aio.2"
HONCHO_ARM64 = {
    HONCHO_FAILED: "sha256:83c3e43cc79ef5f61e31260af4741255d9d884fcde7b5bb589f5de780a19c997",
    HONCHO_SEED: "sha256:615af2b7aa219ae8128eb6996626f9b626af478fa3679b1b878757b980b8fa53",
}
CONTINUITY = ("read_previous", "write_new", "read_after_recreation")


def _honcho_recovery(source, arm):
    """Separate the one non-booting predecessor from mandatory direct upgrades."""
    history = source["history"]
    failed = HONCHO_ARM64[HONCHO_FAILED]
    matches = [
        (tag, cpu)
        for tag, images in history.items()
        for cpu, pin in images.items()
        if pin == failed
    ]
    if HONCHO_FAILED not in history and not matches:
        return
    if (
        matches != [(HONCHO_FAILED, "linux/arm64")]
        or source.get("floor") != HONCHO_SEED
        or source.get("versions") != [HONCHO_SEED, HONCHO_FAILED]
        or {tag: v["linux/arm64"] for tag, v in history.items()} != HONCHO_ARM64
    ):
        raise Hold("Unexpected Honcho ARM64 recovery history")
    del arm["upgrades"][HONCHO_FAILED]
    arm["recovery"] = {
        "failed_tag": HONCHO_FAILED,
        "failed_image": failed,
        "seed_tag": HONCHO_SEED,
        "seed_image": HONCHO_ARM64[HONCHO_SEED],
        "failure": {"exit_code": None, "reason": None, "receipt": None},
        "candidate": dict.fromkeys((*CONTINUITY, "receipt")),
        "restore": dict.fromkeys((*CONTINUITY, "independent_backup", "receipt")),
    }


# The origin covers both registries, all historical platforms, the signed PR
# chain and release state. A different controller run still needs fresh proof.
GB_OLD = "v0.60.607.0-aio.1"
GB_OLD_PIN = "sha256:5e0cd5de45f4dfeb5a97ac8c571f619400712a92545164282b733be82177adc8"
GB_ORIGIN = "sha256:38662cccdaf1cd1c6e8d8671ef7dd6874e4da630d721b59263c1edc31ae6a931"
GB_SOURCE = "69b22e3bbdb2f5b5701524c5bd3d10581481ea6d"
GB_RESERVATION = "94d04531a74907ff35aa730c915a43982b31d14e685ff732f6fba4550beeedc8"
GB_PRIOR_CONTROLLER = "cc13b2a2bae4a431fcd8d6e7cf0e2a1cf596b89d"
GB_CPU = "linux/amd64"
GB_CHECKS = {
    "safeguards": (
        "advisory_published",
        "unattended_migration_blocked",
        "arm64_pin_checked",
        "legacy_paths_preserved",
        "independent_review",
    ),
    "refusal": (
        "home_writable",
        "pgdata_owner_verified",
        "before_migration",
        "copy_unchanged",
        "original_unchanged",
    ),
    "prepared": (
        *CONTINUITY,
        "separate_stopped_copy",
        "pgdata_only",
        "inventory_verified",
        "grants_and_credentials",
        "documents_graph_vectors",
        "source_writer_preserved",
        "original_unchanged",
    ),
    "restore": (
        *CONTINUITY,
        "independent_backup",
        "original_owners",
        "original_schema",
        "grants_and_credentials",
        "documents_graph_vectors",
        "source_writer_preserved",
    ),
}


def _gbrain_plan(source, platform, subject, upgrades):
    if (
        platform != "linux/amd64"
        or not DIGEST.fullmatch(subject)
        or subject
        in {pin for pins in source["history"].values() for pin in pins.values()}
        or source["state"]["main_sha"] != GB_SOURCE
        or source["state"]["version"] != "v0.60.881.0-aio.1"
        or source["history"].get(GB_OLD, {}).get(platform) != GB_OLD_PIN
        or digest(_canonical(source)) != GB_ORIGIN
    ):
        raise Hold("Unreviewed GBrain assisted migration pair")
    upgrades[GB_OLD] = {
        "from": GB_OLD_PIN,
        "assisted": {
            "mode": "offline-copy-only",
            "target": subject,
            "first_observation": None,
            "postgres": "17",
            "owner_change": "100:102->997:997",
            "schema_change": "294->358",
            "restore_image": GB_OLD_PIN,
            **{
                k: dict.fromkeys((*fields, "receipt"))
                for k, fields in GB_CHECKS.items()
            },
        },
    }
    upgrades[GB_OLD]["assisted"]["refusal"]["reason"] = None


def upgrade_plan(app, source, platform, subject):
    """Require direct tests except for reviewed platform-specific cases."""
    plan = {
        "upgrades": {
            tag: {
                "from": pins[platform],
                "upgrade": None,
                "rollback": None,
                "receipt": None,
            }
            for tag, pins in source["history"].items()
        }
    }
    if app == "honcho-aio" and platform == "linux/arm64":
        _honcho_recovery(source, plan)
    if app == "gbrain-aio" and (
        source["state"]["version"] == "v0.60.881.0-aio.1"
        or source["state"]["main_sha"] == GB_SOURCE
    ):
        _gbrain_plan(source, platform, subject, plan["upgrades"])
    return plan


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


def assisted_identity(build):
    """Only a new, independently inspected run for this reservation may qualify."""
    issuer = build["identity"]
    fleet = issuer.get("fleet")
    facts = build.get("facts", {}).get(GB_CPU, {})
    subject = build["platforms"][GB_CPU]
    if (
        build["reservation"] != GB_RESERVATION
        or build["build_run"] == "50573091108"
        or not isinstance(fleet, str)
        or not SHA.fullmatch(fleet)
        or fleet == GB_PRIOR_CONTROLLER
        or facts.get("subject") != subject
        or not DIGEST.fullmatch(str(facts.get("config")))
        or set(build["platforms"]) != {GB_CPU}
    ):
        raise Hold("Assisted migration requires a fresh reserved native build")
    return {"controller": fleet, "config": facts["config"]}


def assisted_decision(doc):
    """Commit to every field, including the hash of the entire hosted build."""
    return digest(_canonical({"purpose": "gbrain-offline-607-v1", "report": doc}))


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
            sorted(row) == history_platforms(repo, tag)
            and set(build["platforms"]) <= set(row)
            and all(DIGEST.fullmatch(pin) for pin in row.values())
            for tag, row in history.items()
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
            **upgrade_plan(repo.name, source, platform, subject),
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
        exception = matrix[platform]["upgrades"].get(GB_OLD, {}).get("assisted")
        if exception is not None:
            exception.update(assisted_identity(build))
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
        "docker_man": manager.challenge(
            build,
            revs,
            {
                "unraid": None,
                "current": None,
                "saved": {rev: None for rev in revs},
                "receipt": None,
            },
            signed,
            origin=digest(_canonical(source)),
        ),
    }


def _outcome(data, fields):
    if any(data.get(k) != "passed" for k in fields) or not DIGEST.fullmatch(
        str(data.get("receipt"))
    ):
        raise Hold("Independent test failed, skipped or missing its receipt")


def check_assisted_plan(plan, row, host, proof, envelope):
    """Apply the same bound shape and outcomes during rollback escrow replay."""
    expected = plan["upgrades"].get(GB_OLD, {})
    if "assisted" not in expected:
        if any("assisted" in entry for entry in row["upgrades"].values()):
            raise Hold("Unexpected assisted upgrade")
        return
    build = retained_build(proof)
    doc = proof["attestation"]["document"]
    if (
        doc["evidence"] != digest(_canonical(build))
        or build["platforms"] != envelope["qualification"]["candidate"]
        or build["index"] != envelope["index"]
        or doc["index"] != build["index"]
        or doc["reservation"] != build["reservation"]
        or doc["build_run"] != build["build_run"]
        or doc["source"] != GB_SOURCE
        or build["source"] != GB_SOURCE
    ):
        raise Hold("Assisted recovery build identity changed")
    expected["assisted"].update(assisted_identity(build))
    _same(plan["upgrades"], row["upgrades"])
    if row.get("subject") != expected["assisted"]["target"]:
        raise Hold("Unexpected assisted target")
    for tag, entry in row["upgrades"].items():
        if tag != GB_OLD:
            _outcome(entry, ["upgrade", "rollback"])
    if host != doc["docker_man"]:
        raise Hold("Changed assisted Docker Manager evidence")
    record = _verify_assisted(row, host)
    _assisted_dates(record, build, doc)
    return record


def _assisted_dates(record, build, doc, now=None):
    try:
        completed = datetime.fromisoformat(build["identity"]["completed"])
        first = datetime.fromisoformat(record["first_observation"])
        when = datetime.fromisoformat(doc["measured_at"])
        end = when if now is None else now
        valid = (
            completed.tzinfo
            and completed <= first <= when <= end
            and end - first <= timedelta(hours=72)
        )
    except (ValueError, TypeError):
        valid = False
    if not valid:
        raise Hold("Missing, stale or premature assisted observation")


def _verify_assisted(row, host):
    # _same already requires the exact plan, pins and field sets.
    record = row["upgrades"][GB_OLD]["assisted"]
    if record["refusal"]["reason"] != "Check existing database and home ownership":
        raise Hold("Unexpected GBrain refusal")
    seen = {host["receipt"], row["workload"]["receipt"], row["stateful"]["receipt"]}
    seen.update(v["receipt"] for k, v in row["upgrades"].items() if k != GB_OLD)
    if host.get("mode") in manager.REPLAYS:
        seen.add(host["reference"])
        seen.update(host["supplement"].values())
    for part, fields in GB_CHECKS.items():
        result = record[part]
        _outcome(result, fields)
        if result["receipt"] in seen:
            raise Hold("GBrain assisted stages require independent receipts")
        seen.add(result["receipt"])
    return record


def _verify_recovery(row):
    record = row["recovery"]
    code = record["failure"]["exit_code"]
    if (
        type(code) is not int
        or not 1 <= code <= 255
        or record["failure"]["reason"] != "exec format error"
    ):
        raise Hold("Expected the historical Honcho ARM64 executable format failure")
    _outcome(record["failure"], ())
    _outcome(record["candidate"], CONTINUITY)
    _outcome(record["restore"], (*CONTINUITY, "independent_backup"))
    receipts = {record[part]["receipt"] for part in ("failure", "candidate", "restore")}
    if len(receipts) != 3 or row["upgrades"][HONCHO_SEED]["receipt"] in receipts:
        raise Hold("Recovery and direct upgrade require distinct evidence")


def _same(template, actual):
    if isinstance(template, dict):
        if not isinstance(actual, dict) or template.keys() != actual.keys():
            raise Hold("Unexpected or missing field evidence")
        for k, v in template.items():
            _same(v, actual[k])
    elif template is not None and template != actual:
        raise Hold("Field evidence belongs to another release")


def verify(repo, source, build, signed_doc, key, now):
    if set(signed_doc) != {"document", "signature"}:
        raise Hold("Missing field attestation")
    doc = signed_doc["document"]
    fingerprint = signed(key, doc, signed_doc["signature"])
    return measurements(
        repo,
        source,
        build,
        doc,
        now,
        {"attestor": fingerprint, "evidence": digest(_canonical(signed_doc))},
    )


def measurements(repo, source, build, doc, now, provenance):
    """Validate actual measurements separately from their approval mechanism."""
    _same(challenge(repo, source, build), doc)
    try:
        when = datetime.fromisoformat(doc["measured_at"])
    except (TypeError, ValueError):
        raise Hold("Missing or invalid measurement time") from None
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
    decision = None
    if host.get("mode") in manager.REPLAYS:
        decision = manager.verify(doc, build, now, provenance, signed)
    else:
        _outcome(host, ["current"])
        if not re.fullmatch(r"[0-9]+\.[0-9]+(?:\.[0-9]+)?", host["unraid"]) or any(
            v != "passed" for v in host["saved"].values()
        ):
            raise Hold("Incomplete Unraid upgrade matrix")
        if host.get("mode") == "native":
            decision = {"mode": "native", "receipt": host["receipt"]}
    receipts = {}
    for platform, row in doc["platforms"].items():
        tests = CASES | NATIVE | IMAGE_CASES[repo.name]
        for check in row["upgrades"].values():
            if "assisted" not in check:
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
            **provenance,
        }
        if decision:
            receipts[platform]["manager"] = decision
        if "assisted" in row["upgrades"].get(GB_OLD, {}):
            if provenance.get("review") != "registry-publish":
                raise Hold("Protected review required for assisted migration")
            record = _verify_assisted(row, host)
            _assisted_dates(record, build, doc, now)
            receipts[platform]["assisted"] = record
            receipts[platform]["decision"] = assisted_decision(doc)
        if "recovery" in row:
            _verify_recovery(row)
            receipts[platform]["recovery"] = row["recovery"]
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
    return bundle(store, repo, source, build, objects, attestation, state)


def bundle(store, repo, source, build, objects, attestation, state):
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
    manager.check_layers(store, proof["attestation"]["document"])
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
