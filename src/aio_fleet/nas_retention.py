"""Retire staging bytes only after closure and three verified public OCI backups.

The existing archive worker owns rotation of releases/. This module never
replaces or deletes a public backup. Its host adapter provides a read-only
window check which verifies the versioned tars and their descriptor closure.
"""

import re
from datetime import date, datetime
from types import SimpleNamespace

from aio_fleet import nas_archive as nas
from aio_fleet import nas_custody as custody
from aio_fleet import nas_release
from aio_fleet import release_gate as gate
from aio_fleet import release_readback as public
from aio_fleet.evidence_store import _canonical
from aio_fleet.hosted_receipts import positive
from aio_fleet.journal import transaction
from aio_fleet.nas_archive import require
from aio_fleet.public_release import DIGEST, SHA, VERSION


def _cursor(last, data):
    """A protected empty selection advances the cursor but leaves last intact."""
    previous, current = last["claim"]["closed"], data["closed"]
    try:
        if any(
            date.fromisoformat(value).isoformat() != value
            for value in (previous, current)
        ):
            return False
    except (ValueError, TypeError):
        return False
    return current == previous or (
        current > previous
        and isinstance(data.get("empty"), str)
        and re.fullmatch("[a-f0-9]{64}", data["empty"]) is not None
    )


def closed(ledger, policy):
    """Derive the only eligible reservation from a pinned protected ledger."""
    data, repo = ledger.data, ledger.repo
    gate.enrolled(repo.name, policy)
    require(
        gate.single_host(policy)
        and data["repo"] == repo.github_repo
        and data["schema"] == 1
        and not data.get("writer")
        and data["active"] is None
        and data.get("last")
        and ledger.head == ledger._remote(),
        "Require an idle, closed single-host channel",
    )
    last = data["last"]
    key = last["id"]
    nas._prefix(repo.name, key)
    require(
        _cursor(last, data)
        and last["claim"]["version"] == data["floor"]
        and transaction(last["claim"]) == key,
        "Different closed reservation",
    )
    records = last["records"]
    require(
        set(records)
        == {
            "source",
            "build",
            "evidence",
            "distribution",
            "smoke",
            "github_release",
            "listing",
        },
        "Incomplete or withdrawn reservation",
    )
    # Reapply the existing distribution, origin and immutable tag checks without
    # reopening a reservation or giving the worker any ledger write access.
    shadow = SimpleNamespace(repo=repo, data={**data, "active": last})
    item = public.subject(shadow, policy, key)
    smoke = records["smoke"]
    expected = {
        name + "-" + p.split("/")[1]
        for name in public.REGISTRIES
        for p in item["platforms"]
    }
    release = records["github_release"]
    row = records["evidence"]
    nas_release.prior(repo, key, records["source"], policy, row, row["archive"])
    verified = row["signed"]["recovery"]["document"]
    require(
        item["index"] == verified["index"] == last["image"]["index"]
        and item["version"] == verified["version"] == data["floor"] == release["tag"]
        and item["source"] == release["source"]
        and positive(release["id"])
        and smoke["subject"] == transaction(item)
        and smoke["run"]["attempt"] == 1
        and smoke["run"]["path"] == gate.SMOKE
        and set(smoke["receipts"]) == expected
        and all(
            isinstance(row, dict)
            and set(row) == {"config", "record"}
            and all(isinstance(v, str) and DIGEST.fullmatch(v) for v in row.values())
            for row in smoke["receipts"].values()
        )
        and records["listing"]["catalog"]
        and records["listing"]["feed"]
        and ledger.head == ledger._remote(),
        "Closed release or public verification changed",
    )
    previous = last["image"]["previous"]
    require(
        previous["ghcr"] == previous["dockerhub"] and previous["ghcr"] != item["index"],
        "Missing or ambiguous rollback image",
    )
    return {
        "app": repo.name,
        "head": ledger.head,
        "reservation": key,
        "release": release,
        "receipt": verified["receipt"],
        "index": item["index"],
        "previous": previous["ghcr"],
    }


def instant(value):
    when = datetime.fromisoformat(value)
    require(when.tzinfo is not None, "Publication time must have a timezone")
    return when


def window(channel, entries):
    """Require the current, immediate predecessor and one older verified release."""
    require(
        isinstance(entries, list) and len(entries) == 3,
        "Three verified release backups required",
    )
    order = []
    rows = [entry["release"] for entry in entries]
    for entry, row in zip(entries, rows, strict=True):
        nas.version(entry["version"])
        require(
            set(entry) == {"release", "version", "bytes", "sha256", "objects"}
            and set(row) == {"tag", "digest", "at", "github_id"}
            and DIGEST.fullmatch(row["digest"])
            and (
                re.fullmatch("sha-[0-9a-f]{40}", row["tag"])
                if row["github_id"] is None
                else positive(row["github_id"]) and VERSION.fullmatch(row["tag"])
            )
            and positive(entry["bytes"]) <= 4 * 1024**3 + 8 * 1024**2
            and re.fullmatch("[0-9a-f]{64}", entry["sha256"])
            and positive(entry["objects"]) <= 2000,
            "Invalid verified backup entry",
        )
        order.append(instant(row["at"]))
    release = channel["release"]
    require(
        all(len({row[k] for row in rows}) == 3 for k in ("digest", "tag"))
        and order[0] > order[1] > order[2]
        and order[0] == instant(release["published_at"])
        and rows[0]["github_id"] == release["id"]
        and rows[0]["tag"] == release["tag"]
        and rows[0]["digest"] == channel["index"]
        and rows[1]["digest"] == channel["previous"],
        "Published history does not replace this staging inventory",
    )
    return transaction({"app": channel["app"], "current": entries})


def _plan(channel, entries, versions):
    key = channel["reservation"]
    prefix = nas._prefix(channel["app"], key)
    receipt = channel["receipt"]
    require(
        receipt["versions"] == nas.digest(_canonical(versions))
        and receipt["objects"] == len(versions)
        and prefix + "inventory" in versions
        and all(
            k.startswith(prefix)
            and re.fullmatch("inventory|[0-9a-f]{64}", k[len(prefix) :])
            and nas.version(v)
            for k, v in versions.items()
        ),
        "Retirement requires the complete signed version set",
    )
    return {
        "schema": 1,
        "channel": transaction(channel),
        "window": window(channel, entries),
        "versions": versions,
    }


def prepare(ledger, policy, reader, store, backups):
    """Use the independent reader and a fresh store before persisting the plan."""
    channel = closed(ledger, policy)
    key = channel["reservation"]
    prefix = nas._prefix(channel["app"], key)
    receipt = channel["receipt"]
    restored = nas.restore(reader, store, ledger.repo, key, receipt)
    require(
        restored == _verify_recovery(ledger, policy, channel, store),
        "Different restored candidate",
    )
    plan = _plan(channel, backups.check(deep=True), nas.versions(reader, prefix))
    require(
        ledger.head == ledger._remote() and backups.app == channel["app"],
        "Publication changed during independent restore",
    )
    return plan


def _verify_recovery(ledger, policy, channel, store):
    key, receipt = channel["reservation"], channel["receipt"]
    records = ledger.data["last"]["records"]
    evidence = records["evidence"]
    source, verified, proof = custody.verify_material(
        store,
        ledger.repo,
        key,
        receipt["inventory"],
        evidence["fleet"],
        evidence["build"],
        policy["attestor"],
    )
    require(
        proof["approved_source"] == source
        and transaction(source) == evidence["source"]
        and verified["index"] == channel["index"],
        "Different restored candidate",
    )
    # This is the last chance to compare public pulls with the original native
    # qualification. The three published backups do not retain the build ZIPs.
    for platform, facts in proof["facts"].items():
        arch = platform.split("/")[1]
        require(
            all(
                records["smoke"]["receipts"][f"{registry}-{arch}"]["config"]
                == facts["config"]
                for registry in public.REGISTRIES
            ),
            "Public smoke configuration differs from restored native evidence",
        )
    return verified, proof


def replan(
    ledger,
    policy,
    reader,
    scratch,
    backups,
    *,
    prior_head,
    prior_plan,
    prior_token,
    recovered,
):
    """Read only. Reapprove an interrupted cleanup at a new, independently checked head."""
    require(
        isinstance(prior_head, str)
        and SHA.fullmatch(prior_head)
        and prior_head != ledger.head
        and transaction(prior_plan) == prior_token,
        "Expected the original approved plan and head",
    )
    channel = closed(ledger, policy)
    entries = backups.check(deep=True)
    versions = prior_plan["versions"]
    require(
        backups.app == channel["app"]
        and prior_plan == _plan({**channel, "head": prior_head}, entries, versions),
        "Prior closure, signed versions or published backups changed",
    )
    prefix = nas._prefix(channel["app"], channel["reservation"])
    index = prefix + "inventory"
    found = nas.versions(reader, prefix)
    require(
        index in found and found.items() < versions.items(),
        "Require a partial, unchanged inventory",
    )
    _verify_recovery(ledger, policy, channel, recovered)
    root = channel["receipt"]["inventory"]
    data = nas.bundle._document(recovered, root)
    pins = {**nas._objects(prefix, data), index: root}
    require(
        channel["receipt"]
        == nas._receipt(ledger.repo, channel["reservation"], data, root, versions)
        and pins.keys() == versions.keys()
        and not any((scratch.root / "objects").iterdir())
        and not any((scratch.root / "bindings").iterdir()),
        "Use a fresh scratch store and the original recovered inventory",
    )
    for name, version in found.items():
        nas._read(reader, scratch, name, pins[name], version)
    require(
        ledger.head == ledger._remote() and nas.versions(reader, prefix) == found,
        "Staging or release changed during independent review",
    )
    return _plan(channel, entries, versions)


def retire(ledger, policy, writer, plan, token, backups):
    """Run under the archive lock. Retrying a lost response needs the same plan."""
    require(transaction(plan) == token, "Unreviewed staging retirement")
    channel = closed(ledger, policy)
    prefix = nas._prefix(channel["app"], channel["reservation"])
    index = prefix + "inventory"
    approved = plan["versions"]
    require(
        backups.app == channel["app"]
        and plan == _plan(channel, backups.check(deep=True), approved),
        "Verified backup or staging plan changed",
    )

    def check():
        require(
            ledger.head == ledger._remote()
            and window(channel, backups.check()) == plan["window"],
            "Release or retained images changed during staging retirement",
        )
        found = nas.versions(writer, prefix)
        require(
            found.items() <= approved.items() and (not found or index in found),
            "Unrecognized or incomplete staging versions",
        )
        return found

    found = check()
    # Keep the inventory in place until every data version has gone. Never
    # delete a key without its exact version ID. Never remove a newer version.
    pending = sorted(set(found) - {index})
    for pos, name in enumerate(pending):
        if pos and pos % 64 == 0:
            require(found == check(), "Staging changed mid-retirement")
        writer.delete_object(
            Bucket=nas.BUCKET, Key=name, VersionId=nas.version(approved[name])
        )
        del found[name]
    require(found == check(), "Staged objects remain")
    if index in found:
        writer.delete_object(
            Bucket=nas.BUCKET, Key=index, VersionId=nas.version(approved[index])
        )
    require(not check(), "Inventory retirement incomplete")
    return {"retired": transaction(plan), "app": channel["app"], "retained": 3}
