"""Retain the exact pre-release latest and reconstruct it without registry access.

A release can start from an older Docker manifest or an OCI index. Do not
re-encode the source bytes. Recovery does not authorize any registry writes.
"""

import io
import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from aio_fleet import docker_manager, field_evidence
from aio_fleet import registry_transport as registry
from aio_fleet.manifest import load_manifest
from aio_fleet.archive_audit import MAX_TAR
from aio_fleet.evidence_store import _canonical
from aio_fleet.field_evidence import (
    assisted_decision,
    check_assisted_plan,
    upgrade_plan,
)
from aio_fleet.image_statements import LIMIT
from aio_fleet.journal import transaction
from aio_fleet.promotion import Hold, verify
from aio_fleet.public_release import DIGEST, VERSION
from aio_fleet.qualified_transfer import digest, hash_file
from aio_fleet.sealed_transfer import _unique

DOCKER_LIST = "application/vnd.docker.distribution.manifest.list.v2+json"
DOCKER_IMAGE = "application/vnd.docker.distribution.manifest.v2+json"


def old_manifest(raw, pin, platforms):
    if not raw or len(raw) > LIMIT or digest(raw) != pin:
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
        if len(index["manifests"]) > 32:
            raise Hold("Too many historical manifests")
        for child in index["manifests"]:
            key, size = descriptor(child)
            if size > LIMIT:
                raise Hold("Oversized historical manifest")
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
            if len(sizes) > 1024 or sum(sizes.values()) > MAX_TAR * len(
                item["history"]
            ):
                raise Hold("Unbounded historical image")
            endpoint.verify_object(key, size)
    return index["mediaType"]


def target(source):
    previous = source["indexes"]["latest"]
    tags = [t for t in source["history"] if source["indexes"][t] == previous]
    if (
        not DIGEST.fullmatch(previous)
        or len(tags) != 1
        or not (VERSION.fullmatch(tags[0]) or re.fullmatch("sha-[0-9a-f]{40}", tags[0]))
        or source["previous"] != dict.fromkeys(("dockerhub", "ghcr"), previous)
    ):
        raise Hold("Ambiguous stable baseline")
    return {"tag": tags[0], "previous": previous, "history": source["history"][tags[0]]}


def capture(store, clients, item, *, current=True):
    """Read both registries and keep one copy of each digest. No login or build."""
    previous = item["previous"]
    tag = item["tag"]
    seen = set()

    def inspect(client):
        raw = client.read(tag)
        old_manifest(raw, previous, item["history"])
        if client.read(previous) != raw or current and client.read("latest") != raw:
            raise Hold("Historical image no longer available by digest")
        return raw

    def keep(key, raw):
        if not raw or len(raw) > LIMIT or digest(raw) != key:
            raise Hold("Unexpected source manifest")
        store.ingest(io.BytesIO(raw), key, len(raw))
        seen.add((key, len(raw)))
        return raw

    first, second = clients
    raw = keep(previous, inspect(first))

    def retain(key, size):
        first.verify_object(key, size, retain=store)
        seen.add((key, size))

    writer = SimpleNamespace(
        read=lambda key: keep(key, first.read(key)), verify_object=retain
    )
    media = graph(writer, raw, item)
    if graph(second, inspect(second), item) != media:
        raise Hold("Different historical media types")
    for client in clients:
        if inspect(client) != raw:
            raise Hold("Stable image changed during archival")
    if replay(store, previous, dict(seen), [item["history"]]) != seen:
        raise Hold("Incomplete historical capture")
    return sorted(seen), media


def replay(store, previous, sizes, histories, *, output=None):
    """Rebuild a digest-closed object list from a trusted pin and tested histories."""
    seen = set()

    def check(key, size):
        if sizes.get(key) != size:
            raise Hold("Missing previous object from inventory")
        store.verify(key, size)
        seen.add((key, size))

    def read(key):
        size = sizes.get(key, 0)
        if not 0 < size <= LIMIT:
            raise Hold("Missing or oversized previous manifest")
        with store.open(key, size) as stream:
            raw = stream.read()
        seen.add((key, size))
        return raw

    raw = read(previous)
    # A matching manifest is mandatory for every platform of a tested upgrade.
    # Do not infer rollback from the newest formal release name.
    history = None
    for row in histories:
        try:
            old_manifest(raw, previous, row)
        except Hold:
            continue
        history = row
        break
    if not history:
        raise Hold("Previous image does not match a tested upgrade")
    endpoint = SimpleNamespace(read=read, verify_object=check)
    media = graph(endpoint, raw, {"previous": previous, "history": history})
    if output is not None:
        output.mkdir(mode=0o700)
        blobs = output / "blobs/sha256"
        blobs.mkdir(parents=True)
        for key, size in sorted(seen):
            path = blobs / key[7:]
            with store.open(key, size) as src, path.open("xb") as dest:
                shutil.copyfileobj(src, dest, 1024 * 1024)
            if path.stat().st_size != size or "sha256:" + hash_file(path) != key:
                raise Hold("Damaged offline rollback export")
        root = {
            "mediaType": media,
            "digest": previous,
            "size": len(raw),
            "annotations": {"org.opencontainers.image.ref.name": "previous"},
        }
        (output / "oci-layout").write_bytes(_canonical({"imageLayoutVersion": "1.0.0"}))
        (output / "index.json").write_bytes(
            _canonical({"schemaVersion": 2, "manifests": [root]})
        )
    return seen


def _manager_replay(store, envelope, proof):
    """Re-derive the selected form from trusted policy, even on offline rollback."""
    doc = proof["attestation"]["document"]
    build = field_evidence.retained_build(proof)
    saved = envelope["qualification"].get("receipts", {})
    if not (
        docker_manager.selection(
            {
                "repo": envelope["repo"],
                "source": envelope["qualification"].get("main_sha"),
            }
        )
        is not None
        or docker_manager.selection(build) is not None
        or "mode" in doc.get("docker_man", {})
        or any("manager" in r for r in saved.values())
    ):
        return
    repo = load_manifest(Path("fleet.yml")).repo("gbrain-aio")
    if (
        envelope["repo"] != repo.github_repo
        or proof["attestation"] != {"document": doc}
        or proof["measured_at"] != doc["measured_at"]
        or build["index"] != envelope["index"]
        or build["reservation"] != envelope["reservation"]
        or build["build_run"] != envelope["build_run"]
    ):
        raise Hold("Changed Docker Manager custody")
    state = field_evidence.measurements(
        repo,
        proof["approved_source"],
        build,
        doc,
        datetime.fromisoformat(proof["measured_at"]),
        {"review": "registry-publish", "evidence": "sha256:" + transaction(doc)},
    )
    if _canonical(state) != _canonical(envelope["qualification"]) or not doc[
        "docker_man"
    ].get("mode"):
        raise Hold("Changed Docker Manager decision")
    docker_manager.check_layers(store, doc)


def from_bundle(store, envelope, proof, pins, *, output=None):
    """Require the previous stable graph, including any manual shipment, in escrow."""
    previous = envelope["previous"]["dockerhub"]
    if (
        not DIGEST.fullmatch(previous)
        or previous == envelope["index"]
        or envelope["previous"] != dict.fromkeys(("dockerhub", "ghcr"), previous)
    ):
        raise Hold("Changed previous image binding")
    evidence = proof["attestation"]["document"]["platforms"]
    expected = envelope["qualification"]["candidate"]
    if not evidence or set(evidence) != set(expected):
        raise Hold("Inconsistent recovery platforms")
    # The approved source binds the full original index. A narrower candidate
    # must still escrow every old platform and statement, including ARM64.
    source = proof["approved_source"]
    if proof["attestation"]["document"].get("origin") != digest(_canonical(source)):
        raise Hold("Previous image differs from the qualified origin")
    item = target(source)
    if (
        previous != item["previous"]
        or not 2 <= len(source["history"]) <= 3
        or not all(set(expected) <= set(row) for row in source["history"].values())
    ):
        raise Hold("Inconsistent previous release history")
    app = envelope["repo"].split("/")[-1]
    _manager_replay(store, envelope, proof)
    for platform, report in evidence.items():
        plan = upgrade_plan(app, source, platform, expected[platform])
        actual = {tag: row["from"] for tag, row in report["upgrades"].items()}
        required = {tag: row["from"] for tag, row in plan["upgrades"].items()}
        if (
            item["tag"] not in required
            or actual != required
            or ("recovery" in report) != ("recovery" in plan)
        ):
            raise Hold("Inconsistent tested histories")
        assisted = check_assisted_plan(
            plan,
            report,
            proof["attestation"]["document"].get("docker_man"),
            proof,
            envelope,
        )
        receipt = envelope["qualification"].get("receipts", {}).get(platform, {})
        if ("assisted" in receipt) != (assisted is not None) or receipt.get(
            "assisted"
        ) != assisted:
            raise Hold("Inconsistent assisted recovery receipt")
        if assisted is not None and receipt.get("decision") != assisted_decision(
            proof["attestation"]["document"]
        ):
            raise Hold("Assisted decision changed")
        if assisted is not None and (
            receipt.get("review") != "registry-publish"
            or receipt.get("evidence")
            != "sha256:" + transaction(proof["attestation"]["document"])
        ):
            raise Hold("Assisted review provenance changed")
    return replay(store, previous, dict(pins), [item["history"]], output=output)


def endpoints(app, access, guard):
    if access.app != app:
        raise Hold("Unexpected rollback identity")
    return [
        registry.Endpoint(host, owner + app, access, guard)
        for host, owner in zip(registry.HOSTS, ("dub19/", "wgross19/"), strict=True)
    ]
