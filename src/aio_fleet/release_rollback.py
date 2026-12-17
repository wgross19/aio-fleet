"""Restore only the pre-reservation public latest. No rebuilding or tag deletion.

A durable withdrawal intent prevents a crashed rollback from being mistaken
for an interrupted forward promotion. The reservation remains quarantined.
"""

import re
from pathlib import Path
from tempfile import TemporaryDirectory

from aio_fleet import previous_image
from aio_fleet import production_publish as publish
from aio_fleet import release_controller as control
from aio_fleet import release_listing as listing
from aio_fleet import release_origin as origin
from aio_fleet.channel_audit import history_platforms
from aio_fleet.evidence_store import EvidenceStore
from aio_fleet.journal import transaction
from aio_fleet.previous_image import endpoints, graph, old_manifest
from aio_fleet.promotion import Hold, immutable_tags, verify
from aio_fleet.public_release import DIGEST, VERSION, decide
from aio_fleet.release_readback import REGISTRIES


def plan(ledger, doc, key, previous):
    """Derive the only legal target from the reviewed origin, even on partial delivery."""
    _, source = publish.source_record(ledger, doc, key)
    active = ledger.data["active"]
    records = active["records"]
    if (
        not {"source", "build", "evidence"} <= records.keys()
        or set(records)
        - {"source", "build", "evidence", "distribution", "rollback", "restored"}
        or not active["image"]
    ):
        raise Hold("Rollback requires a bound image before smoke acceptance")
    prior = origin.current(ledger.data)
    tags = [name for name in prior["history"] if prior["indexes"][name] == previous]
    if (
        not DIGEST.fullmatch(previous)
        or prior["indexes"]["latest"] != previous
        or prior["previous"] != dict.fromkeys(REGISTRIES, previous)
        or prior["floor"] != ledger.data["floor"]
        or active["origin"] != {**prior, "base": source["base"]}
        or len(tags) != 1
        or not (VERSION.fullmatch(tags[0]) or re.fullmatch("sha-[0-9a-f]{40}", tags[0]))
    ):
        raise Hold("Expected exactly the pinned previous latest")
    history = prior["history"][tags[0]]
    build = records["build"]
    row = records["evidence"]
    state = build["state"]
    candidate = build["index"]
    immutable = list(immutable_tags(state))
    required = {r + "/" + t for r in REGISTRIES for t in immutable}
    complete = required | {r + "/latest" for r in REGISTRIES}
    marks = set(active["verified"])
    if (
        sorted(history) != history_platforms(ledger.repo, tags[0])
        or not all(DIGEST.fullmatch(v) for v in history.values())
        or decide(ledger.repo, state).action != "stage_dockerhub"
        or {k: v for k, v in state.items() if k not in ("candidate", "receipts")}
        != source["state"]
        or not DIGEST.fullmatch(candidate)
        or candidate == previous
        or tags[0] in immutable
        or build["custody"] != row
        or row["reservation"] != key
        or row["app"] != ledger.repo.name
        or row["source"] != transaction(source)
        or row["policy"] != transaction(doc["storage"])
        or active["image"]
        != {
            "index": candidate,
            "platforms": state["candidate"],
            "previous": source["previous"],
            "source": state["main_sha"],
            "tags": immutable,
        }
        or not required <= marks <= complete
        or len(marks) != len(active["verified"])
        or "distribution" in records
        and (
            marks != complete
            or records["distribution"]
            != {
                "index": candidate,
                "destinations": dict.fromkeys(REGISTRIES, state["candidate"]),
            }
        )
    ):
        raise Hold("Unexpected delivery evidence")
    result = {
        "app": ledger.repo.name,
        "reservation": key,
        "source": state["main_sha"],
        "version": state["version"],
        "floor": prior["versions"],
        "previous": previous,
        "tag": tags[0],
        "history": history,
        "index": candidate,
        "candidate": state["candidate"],
        "immutable": immutable,
    }
    if (
        ("rollback" in records and records["rollback"] != result)
        or "restored" in records
        and (
            "rollback" not in records
            or records["restored"] != dict.fromkeys(REGISTRIES, previous)
        )
    ):
        raise Hold("Different rollback intent")
    return result


def before_release(repo, item):
    root = "/repos/" + repo.github_repo
    if (
        listing.prior_releases(repo) != item["floor"]
        or control.chain.tip(repo.github_repo) != item["source"]
        or any(
            listing.reader("GET", root + path + item["version"], missing=True)
            is not None
            for path in ("/git/ref/tags/", "/releases/tags/")
        )
    ):
        raise Hold("Source changed or release metadata already exists")


def snapshot(item, targets):
    seen = {}
    saved = []
    for name, endpoint in zip(REGISTRIES, targets, strict=True):
        raw = endpoint.read(item["tag"])
        old_manifest(raw, item["previous"], item["history"])
        if endpoint.read(item["previous"]) != raw:
            raise Hold("Previous version no longer addressable")
        saved.append(raw)
        for tag in item["immutable"]:
            verify(endpoint.read(tag), item["index"], item["candidate"])
        current = endpoint.read("latest")
        if current == raw:
            seen[name] = item["previous"]
        else:
            seen[name] = verify(current, item["index"], item["candidate"])
    return seen, saved


def rehearsal(repo, history):
    """Independently read both complete historical graphs without push credentials."""
    if history["app"] != repo.name:
        raise Hold("Ambiguous stable baseline")
    item = previous_image.target(history)
    clients = endpoints(repo.name, origin.Anonymous(repo.name), lambda: False)
    with TemporaryDirectory() as directory:
        store = EvidenceStore(Path(directory) / "prior")
        pins, media = previous_image.capture(store, clients, item)
        previous_image.replay(
            store,
            item["previous"],
            dict(pins),
            [item["history"]],
            output=Path(directory) / "offline",
        )
    return {
        "app": repo.name,
        "pin": item["previous"],
        "tag": item["tag"],
        "manifests": dict.fromkeys(REGISTRIES, media),
        "platforms": item["history"],
        "recovered": len(pins),
        "bytes": sum(size for _, size in pins),
    }


def prepare(ledger, doc, key, previous):
    item = plan(ledger, doc, key, previous)
    before_release(ledger.repo, item)
    clients = endpoints(item["app"], origin.Anonymous(item["app"]), lambda: False)
    seen, _ = snapshot(item, clients)
    records = ledger.data["active"]["records"]
    if "rollback" not in records and item["index"] not in seen.values():
        raise Hold("No interrupted or failed stable publication")
    if "restored" in records and seen != records["restored"]:
        raise Hold("Public channel changed after restoration")
    return {"intent": item, "observed": seen}


def execute(ledger, doc, fleet, run, key, previous, recover, approved):
    reviewed = prepare(ledger, doc, key, previous)
    if transaction(reviewed) != approved:
        raise Hold("Rollback changed after review")
    item = reviewed["intent"]
    repo = ledger.repo
    live = control.Authority(repo, "read", doc, fleet, run, item["source"])
    live.full()
    credentials = publish.grants(repo)
    with control.claim(ledger, live, recover) as owner:

        def guard():
            current = ledger.data["active"]
            return (
                current["id"] == key
                and current["records"].get("rollback") == item
                and "restored" not in current["records"]
                and owner.held()
            )

        clients = endpoints(item["app"], credentials, guard)
        seen, old = snapshot(item, clients)
        if seen != reviewed["observed"]:
            raise Hold("Rollback registry views changed")
        types = [
            graph(client, raw, item) for client, raw in zip(clients, old, strict=True)
        ]
        if prepare(ledger, doc, key, previous) != reviewed:
            raise Hold("Public tags changed during recovery checks")
        live.full()
        owner.bind(key, "rollback", item)
        for name, client, raw, media in zip(
            REGISTRIES, clients, old, types, strict=True
        ):
            if seen[name] == previous:
                continue
            live.full()
            before_release(repo, item)
            owner.check()
            if snapshot(item, clients)[0] != seen:
                raise Hold("Registry changed before rollback")
            if not guard():
                raise Hold("Rollback no longer authorized")
            client.put_manifest("latest", raw, media)
            seen[name] = previous
            if snapshot(item, clients)[0] != seen:
                raise Hold("Unverified rollback write")
        live.full()
        if seen != dict.fromkeys(REGISTRIES, previous) or prepare(
            ledger, doc, key, previous
        ) != {"intent": item, "observed": seen}:
            raise Hold("Missing public readback after rollback")
        owner.bind(key, "restored", seen)
    return "Restored previous latest on both registries. Reservation quarantined."
