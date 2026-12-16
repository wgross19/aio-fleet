"""Test one retention-locked public marker with three isolated identities.

A read-only replay takes the original run ID. This separate namespace has
no application, ledger, reservation, attestation, registry or release authority.
"""

import argparse
import json
import os
import re
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from aio_fleet import release_gate as gate
from aio_fleet.archive_stack import PREFIX, ROLES
from aio_fleet.evidence_store import EvidenceStore, _canonical
from aio_fleet.hosted_receipts import positive
from aio_fleet.locked_archive import Vault
from aio_fleet.promotion import Hold
from aio_fleet.qualified_transfer import digest
from aio_fleet.release_build import policy
from aio_fleet.sealed_transfer import _unique


def marker(pin, source):
    if not re.fullmatch("[a-f0-9]{64}", pin):
        raise Hold("Expected reviewed archive fingerprint")
    record = {"format": "aio-archive-drill-v1", "policy": pin, "run": positive(source)}
    raw = _canonical(record)
    return record, (digest(raw), len(raw)), f"{PREFIX}drills/{pin}/{digest(raw)[7:]}"


def exercise(vault, source):
    """No arbitrary object key, uploaded artifact, file or application input."""
    record, pin, ref = marker(vault.policy, source)
    with TemporaryDirectory() as root:
        version = None
        if vault.purpose == "ingest":
            stored = EvidenceStore(Path(root) / "marker")
            if stored.receipt(record) != pin:
                raise Hold("Marker bytes changed")
            version = vault._append(stored, ref, pin)
            if vault._append(stored, ref, pin) != version:
                raise Hold("Duplicate conditional put created another version")
        restored = EvidenceStore(Path(root) / "readback")
        observed = vault._fetch(restored, ref, pin)
        if version is not None and version != observed:
            raise Hold("Archive version changed during marker rehearsal")
        with restored.open(*pin) as stream:
            if stream.read() != _canonical(record):
                raise Hold("Unexpected archive marker")
    return {
        "marker": pin[0],
        "bytes": pin[1],
        "policy": vault.policy,
        "source": source,
        "reader": vault.purpose,
        "version_hash": digest(observed.encode()),
    }


def select(doc, env, run):
    archive = doc["archive"]
    action = env["DRILL_ACTION"]
    prior = env["DRILL_SOURCE"]
    if (
        not archive
        or set(archive) != {"policy", "ingest", "restore"}
        or archive["policy"] != env["DRILL_POLICY"]
        or len(
            {positive(archive["ingest"]), positive(archive["restore"]), gate.REGISTRY}
        )
        != 3
        or action not in ("inspect", "lock", "verify")
        or (
            not re.fullmatch("[1-9][0-9]{0,18}", prior)
            if action == "verify"
            else prior != ""
        )
    ):
        raise Hold("Archive drill is not configured or requested incorrectly")
    source = positive(int(prior)) if prior else positive(run)
    if prior and source == run:
        raise Hold("Expected a separate original marker run")
    marker(archive["policy"], source)
    return source, action


def hosted(stage, purpose):
    gate.check_root()
    _, run = gate.check_context(gate.DRILL, os.environ)
    gate.main_rules()
    doc = policy()
    source, action = select(doc, os.environ, run)
    archive = doc["archive"]
    ids = {**archive, "read": gate.REGISTRY}
    if stage == "preflight" and purpose == "none":
        for p, name in ROLES.items():
            gate.environment(name, ids[p])
        _, pin, _ = marker(archive["policy"], source)
        print(
            "Review archive marker",
            source,
            pin[0],
            pin[1],
            "bytes",
            action,
            archive["policy"],
        )
        return
    if (
        action == "inspect"
        or stage not in {"access", "exercise"}
        or purpose not in ROLES
        or purpose == "ingest"
        and action != "lock"
    ):
        raise Hold("Unexpected archive drill stage")
    gate.environment(ROLES[purpose], ids[purpose], run)
    config = gate.cloud_target(doc, purpose, export=stage == "access")
    if stage == "access":
        return
    vault = Vault(config, archive["policy"], purpose, f"fleet-{run}-1")
    report = exercise(vault, source)
    if (
        purpose == "read"
        and action == "lock"
        and report["version_hash"] != os.environ["PRIMARY_VERSION_HASH"]
    ):
        raise Hold("Publisher read a different primary version")
    print("Verified archive drill", json.dumps(report, sort_keys=True))
    if purpose == "ingest":
        with Path(os.environ["GITHUB_OUTPUT"]).open("a") as out:
            print("version=" + report["version_hash"], file=out)


def rescue(args):
    parser = argparse.ArgumentParser(
        description="Read a marker through the offline backup role only."
    )
    parser.add_argument("config", type=Path)
    parser.add_argument("policy")
    parser.add_argument("session")
    parser.add_argument("source", type=int)
    parser.add_argument("version_hash")
    req = parser.parse_args(args)
    marker(req.policy, req.source)
    config = json.loads(req.config.read_bytes(), object_pairs_hook=_unique)
    vault = Vault(config, req.policy, "rescue", req.session)
    result = exercise(vault, req.source)
    if result["version_hash"] != req.version_hash:
        raise Hold("Different replica from the independent restore job")
    print("Verified independent rescue", json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    if sys.argv[1] == "rescue":
        rescue(sys.argv[2:])
    else:
        hosted(*sys.argv[1:])
