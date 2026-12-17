"""Content-addressed runner inventory for a tested image and its predecessor."""

import json
import re

from aio_fleet import previous_image
from aio_fleet.archive_audit import MAX_TAR
from aio_fleet.evidence_store import _canonical
from aio_fleet.promotion import Hold
from aio_fleet.public_release import DIGEST, decide
from aio_fleet.publisher_policy import APPS
from aio_fleet.sealed_transfer import _unique, recover

LIMIT = 512 * 1024
MAX_BUNDLE = 24 * 1024**3


def _pin(pair, maximum=MAX_TAR):
    if (
        not isinstance(pair, (list, tuple))
        or len(pair) != 2
        or not isinstance(pair[0], str)
        or not DIGEST.fullmatch(pair[0])
        or type(pair[1]) is not int
        or not 0 < pair[1] <= maximum
    ):
        raise Hold("Invalid archive object")
    return tuple(pair)


def check_reservation(app, key):
    if (
        app not in APPS
        or not isinstance(key, str)
        or not re.fullmatch("[a-f0-9]{64}", key)
    ):
        raise Hold("Invalid archive reservation")


def document(store, pin, limit=LIMIT):
    with store.open(*_pin(pin, limit)) as stream:
        raw = stream.read()
    result = json.loads(raw, object_pairs_hook=_unique)
    if _canonical(result) != raw:
        raise Hold("Expected canonical archive metadata")
    return result


def _check_inventory(data, repo, key, policy):
    check_reservation(repo.name, key)
    if (
        set(data)
        != {"format", "repo", "reservation", "policy", "envelope", "proof", "objects"}
        or data["format"] != "fleet-archive-v2"
        or data["repo"] != repo.github_repo
        or data["reservation"] != key
        or data["policy"] != policy
        or not isinstance(data["objects"], list)
        or not 1 <= len(data["objects"]) <= 2200
    ):
        raise Hold("Inventory is for another release, policy or schema")
    pins = [_pin(x) for x in data["objects"]]
    if (
        pins != sorted(pins)
        or len({p[0] for p in pins}) != len(pins)
        or sum(n for _, n in pins) > MAX_BUNDLE
        or _pin(data["proof"], LIMIT) not in pins
        or _pin(data["envelope"], LIMIT) not in pins
    ):
        raise Hold("Duplicate, oversized or incomplete inventory")
    return pins


def verify_bundle(store, repo, key, data, policy):
    """Verify the graph and every retained artifact before accepting the inventory."""
    pins = _check_inventory(data, repo, key, policy)
    for pin in pins:
        store.verify(*pin)
    envelope = document(store, data["envelope"])
    proof = document(store, data["proof"])
    state = envelope["qualification"]
    if (
        envelope["reservation"] != key
        or envelope["scope"] != "production"
        or envelope["repo"] != repo.github_repo
        or decide(repo, state).action != "stage_dockerhub"
        or proof["reservation"] != key
        or proof["repo"] != repo.github_repo
        or proof["index"] != envelope["index"]
        or proof["build_run"] != envelope["build_run"]
        or not proof["artifacts"]
    ):
        raise Hold("Archive proof or qualification mismatch")
    expected = {_pin(data["envelope"]), _pin(data["proof"])}
    expected.update(previous_image.from_bundle(store, envelope, proof, pins))
    expected.update(_pin(pair) for pair in proof["artifacts"].values())
    with recover(
        store,
        repo.name,
        state["main_sha"],
        envelope["build_run"],
        envelope["index"],
        envelope["size"],
        state["candidate"],
    ) as (layout, _, _):
        expected.update(
            ("sha256:" + p.name, p.stat().st_size)
            for p in (layout / "blobs/sha256").iterdir()
        )
    if sorted(expected) != pins:
        raise Hold("Inventory does not match the exact release contents")
    return envelope, proof


def inventory(store, repo, key, envelope, proof, pins, policy):
    data = {
        "format": "fleet-archive-v2",
        "repo": repo.github_repo,
        "reservation": key,
        "policy": policy,
        "envelope": list(envelope),
        "proof": list(proof),
        "objects": [
            list(pair) for pair in sorted({_pin(p) for p in [envelope, proof, *pins]})
        ],
    }
    verify_bundle(store, repo, key, data, policy)
    return data, _pin(store.receipt(data), LIMIT)
