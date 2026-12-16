"""Review an independently signed, single-host recovery without accessing the NAS.

The protected runner can only replay the original successful Actions run.
Loss or expiry before replay stops publication. There is no rebuild fallback.
"""

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from aio_fleet import field_evidence as field
from aio_fleet import nas_archive as nas
from aio_fleet import nas_custody as custody
from aio_fleet import release_gate as gate
from aio_fleet.archive_audit import checked_zip
from aio_fleet.evidence_store import EvidenceStore, _canonical
from aio_fleet.hosted_receipts import download, observe, positive
from aio_fleet.journal import transaction
from aio_fleet.manifest import load_manifest
from aio_fleet.nas_archive import require
from aio_fleet.release_build import stable
from aio_fleet.release_ledger import Ledger
from aio_fleet.sealed_transfer import _unique

JOBS = {
    "preflight": ("ubuntu-24.04", ("Check signed local recovery request",)),
    "ingest": (
        "ubuntu-24.04",
        ("Verify original native ZIPs and both public predecessors",),
    ),
    "restore": (
        "ubuntu-24.04",
        ("Check independent recovery signature", "Retain signed local receipt"),
    ),
}
LIMIT = 48000


def verify(repo, key, source, policy, fleet, head, run, package):
    """Recreate both signing subjects. Trust no caller-selected path or issuer."""
    require(
        gate.single_host(policy)
        and set(package) == {"qualification", "recovery"}
        and len(_canonical(package)) <= LIMIT,
        "Expected signed local custody",
    )
    field_key = policy["attestor"]
    reader_key = policy["archive"]["recovery_key"]
    signed = package["qualification"]
    record = signed["document"]
    response = package["recovery"]
    restored = response["document"]
    build = positive(restored["build"])
    require(
        set(signed) == {"document", "signature"}
        and record["purpose"] == field.NAMESPACE
        and record["repo"] == repo.github_repo
        and record["reservation"] == key
        and record["source"] == source["state"]["main_sha"]
        and record["origin"] == nas.digest(_canonical(source))
        and record["version"] == source["state"]["version"]
        and record["build_run"] == str(build)
        and build != positive(run),
        "Mismatched field evidence",
    )
    field.signed(field_key, record, signed["signature"])
    summary = {
        "scope": "production",
        "repo": repo.github_repo,
        "reservation": key,
        "index": record["index"],
        "build_run": str(build),
        "qualification": source["state"],
    }
    receipt = restored["receipt"]
    expected = custody.subject(
        repo, key, head, fleet, source, build, summary, receipt, field_key, reader_key
    )
    custody.verify_response(response, expected, reader_key)
    return {
        **receipt,
        "source": transaction(source),
        "app": repo.name,
        "archive": run,
        "build": build,
        "fleet": fleet,
        "ledger": head,
        "signed": package,
    }


def replay(store, repo, key, source, policy, row, *, recovering=False):
    """Regenerate the inventory from original artifacts and compare every approved pin."""
    signed = row["signed"]["qualification"]
    now = (
        datetime.now(UTC)
        if not recovering
        else datetime.fromisoformat(signed["document"]["measured_at"])
    )
    pin = custody.assemble(
        store,
        repo,
        key,
        source,
        row["fleet"],
        row["build"],
        signed,
        policy["attestor"],
        now,
        current=not recovering,
    )
    require(
        list(pin) == row["inventory"],
        "Hosted bytes differ from the independently restored inventory",
    )
    data = custody.bundle._document(store, pin)
    require(
        data["proof"] == row["proof"]
        and data["envelope"] == row["envelope"]
        and row["policy"] == nas.FINGERPRINT
        and row["origin"] == nas.ORIGIN
        and row["objects"] == len(data["objects"]) + 1,
        "Unapproved evidence or storage policy",
    )
    store.bind(f"production-{repo.name}-{key}", *row["envelope"])


def prior(repo, key, source, policy, row, run):
    issuer = row["issuer"]
    require(
        issuer["id"] == run
        and issuer["path"] == gate.NAS_ARCHIVE
        and issuer["attempt"] == 1
        and issuer["fleet"] == row["fleet"],
        "Different issuer for a saved NAS receipt",
    )
    expected = verify(
        repo, key, source, policy, issuer["fleet"], row["ledger"], run, row["signed"]
    )
    require(
        _canonical(row) == _canonical({**expected, "issuer": issuer}),
        "Stored receipt changed",
    )
    return row


def receipt(store, repo, key, source, policy, fleet, head, run):
    """First binding must be a successful, owner-reviewed and unchanged run."""
    name = f"nas-custody-{positive(run)}-1"

    def read():
        return observe(run, gate.NAS_ARCHIVE, fleet, JOBS, {name: 65536})

    issuer = read()
    for purpose in ("ingest", "restore"):
        gate.environment(gate.ROLES[purpose], policy["archive"][purpose], run)
    item = issuer["artifacts"][name]
    path = download(store, item)
    with checked_zip(path, item["digest"], {"local.json": LIMIT}) as archive:
        raw = archive.read("local.json")
        package = json.loads(raw, object_pairs_hook=_unique)
    require(
        raw == _canonical(package) and issuer == read(),
        "Custody artifact or issuer changed",
    )
    return {
        **verify(repo, key, source, policy, fleet, head, run, package),
        "issuer": issuer,
    }


def record_pin(row):
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as out:
        print("pin=" + transaction(row), file=out)


def main(stage):
    require(stage in {"preflight", "ingest", "restore"}, "Invalid review step")
    app, key = os.environ["APP"], os.environ["RESERVATION"]
    purpose = "restore" if stage == "restore" else "ingest"

    def check():
        return gate.gate(app, gate.NAS_ARCHIVE, purpose, approved=stage != "preflight")

    doc, fleet, run = check()
    repo = load_manifest(Path("fleet.yml")).repo(app)
    ledger = Ledger(repo)
    stable(repo, key, ledger)
    source = ledger.data["active"]["records"]["source"]
    raw = os.environ["SIGNED_RESULT"].encode()
    require(0 < len(raw) <= LIMIT, "Oversized recovery record")
    package = json.loads(raw, object_pairs_hook=_unique)
    row = verify(repo, key, source, doc, fleet, ledger.head, run, package)
    require(
        str(row["build"]) == os.environ["BUILD_RUN"],
        "Different build supplied for review",
    )
    if stage == "preflight":
        require(
            gate.gate(app, gate.NAS_ARCHIVE, "restore") == (doc, fleet, run),
            "Review changed before approval",
        )
        record_pin(row)
        print(
            "Review local recovery", transaction(row), row["inventory"][0], row["build"]
        )
        return
    require(os.environ["REVIEWED_PIN"] == transaction(row), "Different local recovery")
    if stage == "ingest":
        with TemporaryDirectory() as tmp:
            replay(EvidenceStore(Path(tmp) / "receipt"), repo, key, source, doc, row)
        require(check() == (doc, fleet, run), "Changed review")
        stable(repo, key, ledger)
        record_pin(row)
    else:
        gate.environment(gate.ROLES["ingest"], doc["archive"]["ingest"], run)
        require(check() == (doc, fleet, run), "Changed recovery approval")
        stable(repo, key, ledger)
        with (Path(os.environ["RUNNER_TEMP"]) / "local.json").open("xb") as out:
            out.write(_canonical(package))


if __name__ == "__main__":
    import sys

    main(sys.argv[1])
