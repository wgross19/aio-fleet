"""Verify one distributed reservation and public pulls from both registries."""

import json
import re
from pathlib import Path

from aio_fleet import production_publish as publish
from aio_fleet import release_chain as chain
from aio_fleet.hosted_receipts import platform_names
from aio_fleet.image_statements import public_reader
from aio_fleet.journal import transaction
from aio_fleet.promotion import Hold, immutable_tags, verify
from aio_fleet.public_release import DIGEST, SHA, VERSION, decide
from aio_fleet.publisher_policy import APPS, destinations
from aio_fleet.qualified_transfer import digest
from aio_fleet.release_origin import Anonymous
from aio_fleet.sealed_transfer import _unique

REGISTRIES = ("dockerhub", "ghcr")


def distributed(ledger, doc, key):
    """Require agreement of source, build, archive, image, tags and every checkpoint."""
    repo = ledger.repo
    _, source = publish.source_record(ledger, doc, key)
    active = ledger.data["active"]
    records = active["records"]
    if {"rollback", "restored"} & records.keys():
        raise Hold("Withdrawn reservation is quarantined")
    image = active["image"]
    state = records["build"]["state"]
    evidence = records["evidence"]
    candidate = state["candidate"]
    tags = immutable_tags(state)
    delivery = dict.fromkeys(REGISTRIES, candidate)
    result = {**state, **delivery, "stable_tags": delivery}
    if (
        decide(repo, result).action != "published_smoke"
        or {k: v for k, v in state.items() if k not in ("candidate", "receipts")}
        != source["state"]
        or image
        != {
            "index": records["build"]["index"],
            "platforms": candidate,
            "source": state["main_sha"],
            "previous": source["previous"],
            "tags": list(tags),
        }
        or records["distribution"]
        != {"index": image["index"], "destinations": delivery}
        or records["build"]["custody"] != evidence
        or evidence["reservation"] != key
        or evidence["app"] != repo.name
        or evidence["source"] != transaction(source)
        or evidence["policy"] != transaction(doc["storage"])
        or sorted(active["verified"])
        != sorted(r + "/" + tag for r in REGISTRIES for tag in (*tags, "latest"))
        or not DIGEST.fullmatch(image["index"])
    ):
        raise Hold("Missing complete, verified distribution")
    return result


def subject(ledger, doc, key):
    state = distributed(ledger, doc, key)
    return {
        "app": ledger.repo.name,
        "reservation": key,
        "source": state["main_sha"],
        "version": state["version"],
        "index": ledger.data["active"]["image"]["index"],
        "platforms": state["candidate"],
        "tags": [*immutable_tags(state), "latest"],
    }


def trial():
    """Public immutable historical fixture. Never accept a trial as a release."""
    app = "fastcrw-aio"
    m = json.loads(
        Path("docs/legacy-channels.json").read_bytes(), object_pairs_hook=_unique
    )[app]
    return {
        "app": app,
        "reservation": "trial",
        "source": m["source_tag"][4:],
        "version": "trial",
        "index": m["index"],
        "platforms": m["platforms"],
        "tags": [m["source_tag"]],
    }


def validate(repo, item):
    if (
        set(item)
        != {"app", "reservation", "source", "version", "index", "platforms", "tags"}
        or repo.name not in APPS
        or item["app"] != repo.name
        or not DIGEST.fullmatch(item["index"])
        or not SHA.fullmatch(item["source"])
        or sorted(item["platforms"]) != platform_names(repo)
        or not all(DIGEST.fullmatch(x) for x in item["platforms"].values())
    ):
        raise Hold("Invalid public release subject")
    if item["reservation"] == "trial":
        if item != trial():
            raise Hold("Unregistered public trial")
        return
    if (
        not re.fullmatch("[a-f0-9]{64}", item["reservation"])
        or not VERSION.fullmatch(item["version"])
        or item["tags"]
        != [
            *immutable_tags({"main_sha": item["source"], "version": item["version"]}),
            "latest",
        ]
    ):
        raise Hold("Unexpected public tags")


def target(item, registry):
    first, second = destinations(item["app"])
    if registry not in REGISTRIES:
        raise Hold("Unregistered public registry")
    return "docker.io/" + first if registry == "dockerhub" else second


def observe(repo, item, registry, *, reader=Anonymous):
    validate(repo, item)
    name = target(item, registry)
    client = reader(repo.name)
    for tag in item["tags"]:
        verify(client.read(name + ":" + tag), item["index"], item["platforms"])


def configuration(repo, item, registry, platform, *, reader=public_reader):
    validate(repo, item)
    fetch = reader(repo.name, target(item, registry))
    pin = item["platforms"][platform]
    raw = fetch("manifests", pin)
    manifest = json.loads(raw, object_pairs_hook=_unique)
    cfg = manifest["config"]
    if (
        digest(raw) != pin
        or manifest["schemaVersion"] != 2
        or not DIGEST.fullmatch(cfg["digest"])
    ):
        raise Hold("Public platform manifest differs")
    raw = fetch("blobs", cfg["digest"])
    config = json.loads(raw, object_pairs_hook=_unique)
    if (
        len(raw) != cfg["size"]
        or digest(raw) != cfg["digest"]
        or config["os"] + "/" + config["architecture"] != platform
    ):
        raise Hold("Public configuration differs")
    if item["reservation"] != "trial":
        labels = config["config"]["Labels"]
        if (
            labels["org.opencontainers.image.revision"] != item["source"]
            or labels["org.opencontainers.image.version"] != item["version"]
        ):
            raise Hold("Public image source or release label differs")
    return cfg["digest"]


def live(ledger, doc, key):
    item = subject(ledger, doc, key)
    if chain.tip(ledger.repo.github_repo) != item["source"]:
        raise Hold("Application changed after release")
    for name in REGISTRIES:
        observe(ledger.repo, item, name)
    if (
        ledger.head != ledger._remote()
        or chain.tip(ledger.repo.github_repo) != item["source"]
    ):
        raise Hold("Changed publication or channel during verification")
    return item
