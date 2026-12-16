"""Restore only the pre-reservation public latest. No rebuilding or tag deletion.

A durable withdrawal intent prevents a crashed rollback from being mistaken
for an interrupted forward promotion. The reservation remains quarantined.
"""

import json
import re

from aio_fleet import production_publish as publish
from aio_fleet import registry_transport as registry
from aio_fleet import release_controller as control
from aio_fleet import release_listing as listing
from aio_fleet import release_origin as origin
from aio_fleet.archive_audit import MAX_TAR
from aio_fleet.hosted_receipts import platform_names
from aio_fleet.journal import transaction
from aio_fleet.promotion import Hold, immutable_tags, verify
from aio_fleet.public_release import DIGEST, VERSION, decide
from aio_fleet.qualified_transfer import digest
from aio_fleet.release_readback import REGISTRIES
from aio_fleet.sealed_transfer import _unique

DOCKER_LIST = "application/vnd.docker.distribution.manifest.list.v2+json"
DOCKER_IMAGE = "application/vnd.docker.distribution.manifest.v2+json"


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
        sorted(history) != platform_names(ledger.repo)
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
        or row["policy"] != doc["archive"]["policy"]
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


def endpoints(app, access, guard):
    if access.app != app:
        raise Hold("Unexpected rollback identity")
    return [
        registry.Endpoint(host, owner + app, access, guard)
        for host, owner in zip(registry.HOSTS, ("dub19/", "wgross19/"), strict=True)
    ]


def old_manifest(raw, pin, platforms):
    if not raw or digest(raw) != pin:
        raise Hold("Previous manifest is missing or changed")
    data = json.loads(raw, object_pairs_hook=_unique)
    media = data["mediaType"]
    if media in (registry.INDEX, DOCKER_LIST):
        verify(raw, pin, platforms)
    elif (
        media not in (registry.MANIFEST, DOCKER_IMAGE)
        or data["schemaVersion"] != 2
        or list(platforms.values()) != [pin]
    ):
        raise Hold("Unexpected historical manifest")
    return data


def descriptor(d):
    if (
        not DIGEST.fullmatch(d["digest"])
        or type(d["size"]) is not int
        or not 0 < d["size"] <= MAX_TAR
        or "urls" in d
        or "data" in d
        and not (
            d["mediaType"] == "application/vnd.oci.empty.v1+json"
            and d["data"] == "e30="
            and d["size"] == 2
            and d["digest"] == digest(b"{}")
        )
    ):
        raise Hold("Invalid historical descriptor")
    return d["digest"], d["size"]


def graph(endpoint, raw, item):
    """Verify every child manifest and stream-check each config and layer by digest."""
    index = old_manifest(raw, item["previous"], item["history"])
    manifests = []
    if index["mediaType"] in (registry.INDEX, DOCKER_LIST):
        for child in index["manifests"]:
            key, size = descriptor(child)
            body = endpoint.read(key)
            if not body or len(body) != size or digest(body) != key:
                raise Hold("Historical child changed")
            data = json.loads(body, object_pairs_hook=_unique)
            if data["mediaType"] != child["mediaType"]:
                raise Hold("Historical media mismatch")
            manifests.append(data)
    else:
        manifests.append(index)
    sizes = {}
    for m in manifests:
        if m["schemaVersion"] != 2 or m["mediaType"] not in (
            registry.MANIFEST,
            DOCKER_IMAGE,
        ):
            raise Hold("Unsupported historical image")
        for d in (m["config"], *m["layers"]):
            key, size = descriptor(d)
            if key in sizes:
                if sizes[key] != size:
                    raise Hold("Inconsistent historical size")
                continue
            sizes[key] = size
            if sum(sizes.values()) > MAX_TAR * len(item["history"]):
                raise Hold("Unbounded historical image")
            endpoint.verify_object(key, size)
    return index["mediaType"]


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
    previous = history["indexes"]["latest"]
    known = [tag for tag in history["history"] if history["indexes"][tag] == previous]
    if len(known) != 1 or history["app"] != repo.name:
        raise Hold("Ambiguous stable baseline")
    tag = known[0]
    item = {"previous": previous, "history": history["history"][tag]}
    reports = {}
    clients = endpoints(repo.name, origin.Anonymous(repo.name), lambda: False)
    for name, client in zip(REGISTRIES, clients, strict=True):
        raw = client.read(tag)
        if not raw or client.read(previous) != raw or client.read("latest") != raw:
            raise Hold("Historical image no longer available by digest")
        reports[name] = graph(client, raw, item)
    for client in clients:
        if client.read(tag) != raw or client.read("latest") != raw:
            raise Hold("Historical channel changed during observation")
    return {
        "app": repo.name,
        "pin": previous,
        "tag": tag,
        "manifests": reports,
        "platforms": item["history"],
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
