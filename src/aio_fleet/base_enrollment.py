"""Owner-reviewed, private GHCR recovery of the original overlay only.

The workflow token cannot inventory all owner packages or Actions writers.
Review these separately before dispatch. Never infer absence from a 404.
"""

import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode

from aio_fleet import base_recovery as recovery
from aio_fleet import base_transfer as base
from aio_fleet import registry_readiness as public
from aio_fleet import registry_transport as registry
from aio_fleet import release_gate as gate
from aio_fleet.promotion import Hold
from aio_fleet.qualified_transfer import digest
from aio_fleet.sealed_transfer import _unique

PIN = recovery.BASE_INDEX
TAG = recovery.TAG
NAME = "wgross19/aio-base"
DETAIL = "/users/wgross19/packages/container/aio-base"
# SHA-256 of package ID, original untagged version ID and AMD64 digest
# observed after run 49971483009. Recreating the package is never authorized.
ANCHOR = "ebe1b795917e8dbe3acbfa6f4d69532f7ebf90f789041fb2b4f909a572275b64"
REVIEW = {
    "inspect": "none",
    "version": "private-partial-fleet-only",
    "latest": "private-version-fleet-only",
}


def require(condition, reason):
    if not condition:
        raise Hold(reason)


@contextmanager
def exchange(label, *args):
    """Log fixed operation names and numeric status only, never request data."""
    print(f"Base recovery: {label}", flush=True)
    with registry._response(*args) as response:
        status = response.status
        require(type(status) is int and 100 <= status <= 599, "Invalid HTTP status")
        print(f"Base recovery: {label} HTTP {status}", flush=True)
        yield response


def authorize(env, token):
    op = env.get("OPERATION", "inspect")
    stage = env.get("STAGE", "preflight")
    expected = env.get("EXPECTED_INDEX", "")
    review = env.get("OWNER_REVIEW", "none")
    require(
        token
        and stage in ("preflight", "apply")
        and not (stage == "apply" and op == "inspect")
        and op in REVIEW
        and review == REVIEW[op]
        and expected == ("" if op == "inspect" else PIN)
        and base.PREVIOUS == PIN
        and base.BASELINE == TAG
        and base.PUBLIC == ("docker.io/dub19/aio-base", "ghcr.io/" + NAME),
        "Unexpected enrollment operation, review or pins",
    )
    title = f"Base {op} / {review} / {expected or 'inspect'}"
    prefix = "https://api.github.com/repos/" + gate.REPOSITORY + "/"

    def read(url):
        require(url.startswith(prefix), "Unexpected enrollment evidence endpoint")
        record = public.github(url.removeprefix("https://api.github.com"), token)
        if url == prefix + "actions/runs/" + env["GITHUB_RUN_ID"]:
            require(record.get("display_title") == title, "Changed owner review")
        return record

    gate.check_root()
    _, run = gate.check_context(gate.BASE_ENROLLMENT, env, read)
    gate.main_rules(read)
    publisher = read(prefix + "actions/workflows/aio-base.yml")
    require(
        publisher["path"] == ".github/workflows/aio-base.yml"
        and publisher["state"] == "disabled_manually",
        "Regular base publisher is not paused",
    )
    if op != "inspect":
        gate.environment(
            "registry-publish", gate.REGISTRY, run if stage == "apply" else None, read
        )
    return op, stage


def source():
    for tag in (TAG, "latest"):
        require(
            public.pull("aio-base", tag, registry.HOSTS[0]) == PIN,
            "Docker Hub predecessor changed",
        )


def metadata(token, *, versions=False):
    with exchange(
        "package versions" if versions else "package metadata",
        public.API,
        "GET",
        DETAIL + ("/versions?per_page=100" if versions else ""),
        {
            "Authorization": "Bearer " + token,
            "User-Agent": "aio-fleet",
            "Accept": "application/vnd.github+json",
            "Cache-Control": "no-cache",
        },
    ) as response:
        require(
            response.status == 200 and response.getheader("Link") is None,
            "Incomplete package inventory",
        )
        return json.loads(registry._bytes(response), object_pairs_hook=_unique)


def package(token):
    data = metadata(token)
    require(
        isinstance(data, dict)
        and data["name"] == "aio-base"
        and data["package_type"] == "container"
        and data["visibility"] == "private"
        and data["owner"]["login"] == "wgross19"
        and gate.positive(data["owner"]["id"]) == gate.OWNER
        and gate.positive(data["repository"]["id"]) == gate.FLEET_ID
        and data["repository"]["full_name"] == gate.REPOSITORY,
        "Require a private, owner-controlled package linked to Fleet",
    )
    return gate.positive(data["id"])


@dataclass(frozen=True)
class Inventory:
    # Ordered by the pinned index, not by GitHub's API response order.
    versions: tuple[int, ...]
    tags: frozenset[str]

    def fingerprint(self):
        raw = json.dumps([self.versions, sorted(self.tags)]).encode()
        return hashlib.sha256(raw).hexdigest()


def version_ids(token, children, tags):
    identifier = package(token)
    rows = metadata(token, versions=True)
    require(isinstance(rows, list) and 1 <= len(rows) <= 5, "Unexpected version count")
    ids = {}
    for row in rows:
        pin = row["name"]
        info = row["metadata"]
        names = info["container"]["tags"]
        number = gate.positive(row["id"])
        require(
            pin not in ids
            and number not in ids.values()
            and info["package_type"] == "container"
            and isinstance(names, list)
            and sorted(names) == (sorted(tags) if pin == PIN else []),
            "Unexpected package version",
        )
        ids[pin] = number
    # Only the original untagged AMD64 version, followed in order by
    # successfully staged children, and finally a tagged index are valid.
    order = tuple(children) + (PIN,) if tags else tuple(children)[: len(rows)]
    require(set(ids) == set(order), "Unexpected package graph")
    first = order[0]
    anchor = hashlib.sha256(f"{identifier}:{ids[first]}:{first}".encode()).hexdigest()
    require(anchor == ANCHOR, "Original package identity changed")
    return tuple(ids[pin] for pin in order)


def grant_path(scope):
    return "/token?" + urlencode(
        {"service": "ghcr.io", "scope": f"repository:{NAME}:{scope}"}
    )


def check_private():
    with exchange(
        "anonymous pull",
        "ghcr.io",
        "GET",
        grant_path("pull"),
        {"Cache-Control": "no-cache"},
    ) as response:
        require(response.status in (401, 403), "Anonymous pull not denied")


class Overlay(registry.Endpoint):
    """Read this package and allow only the next missing manifest PUT."""

    host = "ghcr.io"
    prefix = "/v2/" + NAME + "/"
    origin = "https://" + host

    def __init__(self, token, op, check, blobs):
        self.op = op
        self.check = check
        self.blobs = blobs
        self.children = {
            d["digest"]: d["mediaType"] for d in json.loads(blobs[PIN[7:]])["manifests"]
        }
        scope = "pull" if op == "inspect" else "pull,push"
        auth = base64.b64encode(("wgross19:" + token).encode()).decode()
        with exchange(
            "registry grant",
            self.host,
            "GET",
            grant_path(scope),
            {"Authorization": "Basic " + auth},
        ) as response:
            require(response.status == 200, "GHCR grant unavailable")
            value = json.loads(
                registry._bytes(response, 65536), object_pairs_hook=_unique
            )["token"]
            require(
                isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_./+=:-]+", value),
                "Invalid GHCR grant",
            )
        self._grant = value

    def request(self, method, suffix, body=None, **headers):
        if method != "GET":
            require(
                method == "PUT"
                and self.op in ("version", "latest")
                and suffix.startswith("manifests/")
                and isinstance(body, bytes),
                "Unapproved overlay write",
            )
            print("Base recovery: recheck authority before write", flush=True)
            ref, raw, media = self.check()
            require(
                suffix == "manifests/" + ref
                and body == raw
                and headers == {"Content-Type": media},
                "Unapproved overlay write",
            )
        headers["Authorization"] = "Bearer " + self._grant
        headers["Cache-Control"] = "no-cache"
        label = {
            ("GET", "tags"): "tag inventory",
            ("GET", "manifests"): "manifest read",
            ("GET", "blobs"): "blob read",
            ("PUT", "manifests"): "write manifest",
        }.get((method, suffix.partition("/")[0]), "registry exchange")
        return exchange(label, self.host, method, self.prefix + suffix, headers, body)

    def tags(self):
        with self.request("GET", "tags/list") as response:
            require(
                response.status == 200 and response.getheader("Link") is None,
                "Cannot inspect GHCR tags",
            )
            doc = json.loads(
                registry._bytes(response, 65536), object_pairs_hook=_unique
            )
            # GHCR returns an explicit null for an untagged repository.
            require(
                isinstance(doc, dict) and doc.get("name") == NAME and "tags" in doc,
                "Invalid tag inventory",
            )
            values = [] if doc["tags"] is None else doc["tags"]
            require(
                isinstance(values, list)
                and sorted(values) in ([], [TAG], sorted([TAG, "latest"])),
                "Unexpected or incomplete package tags",
            )
            return frozenset(values)

    def inventory(self, token):
        """Reconcile all versions, named refs and bytes before proceeding."""
        for key, raw in self.blobs.items():
            pin = "sha256:" + key
            if pin not in self.children and pin != PIN:
                self.verify_object(pin, len(raw))
        tags = self.tags()
        ids = version_ids(token, self.children, tags)
        present = tuple(self.children)[: len(ids)]
        for pin in self.children:
            expected = self.blobs[pin[7:]] if pin in present else None
            require(self.read(pin) == expected, "Registry child inventory differs")
        index = self.blobs[PIN[7:]]
        require(
            self.read(PIN) == (index if tags else None), "Unexpected registry index"
        )
        for tag in (TAG, "latest"):
            require(
                self.read(tag) == (index if tag in tags else None),
                "Registry tag changed",
            )
        check_private()
        return Inventory(ids, tags)


def next_manifest(target, op, state):
    if op == "version" and not state.tags:
        if len(state.versions) < len(target.children):
            pin = tuple(target.children)[len(state.versions)]
            return pin, target.blobs[pin[7:]], target.children[pin]
        return TAG, target.blobs[PIN[7:]], registry.INDEX
    if op == "latest" and state.tags == {TAG}:
        return "latest", target.blobs[PIN[7:]], registry.INDEX
    raise Hold("Reviewed predecessor missing or tag already present")


def advance(before, after, ref):
    if ref == "latest":
        require(
            after == Inventory(before.versions, frozenset({TAG, "latest"})),
            "Unexpected private tag transition",
        )
    else:
        require(
            after.versions[:-1] == before.versions
            and after.tags == ({TAG} if ref == TAG else set()),
            "Unexpected private version transition",
        )


def enroll(archive, env, token):
    print("Base recovery: verify workflow and review", flush=True)
    op, stage = authorize(env, token)
    print("Base recovery: verify archive", flush=True)
    blobs = recovery.unpack(archive)
    with recovery.checked(blobs) as (_, report, _, raw):
        require(
            report["original_result"] == "failed"
            and report["index"] == PIN
            and report["archive"] == [recovery.ARCHIVE, recovery.ARCHIVE_SIZE]
            and report["objects"] == 14
            and digest(raw) == PIN,
            "Historical archive changed",
        )
        print("Base recovery: verify Docker Hub predecessors", flush=True)
        source()
        package(token)
        check_private()

        def check_write():
            require(authorize(env, token) == (op, stage), "Owner approval changed")
            source()
            require(target.inventory(token) == state, "Inventory changed before write")
            return next_manifest(target, op, state)

        target = Overlay(
            token, op if stage == "apply" else "inspect", check_write, blobs
        )
        state = target.inventory(token)
        if stage == "apply":
            require(
                env.get("EXPECTED_INVENTORY") == state.fingerprint(),
                "Inventory changed after preflight",
            )
            while True:
                ref, body, media = next_manifest(target, op, state)
                target.put_manifest(ref, body, media)
                after = target.inventory(token)
                advance(state, after, ref)
                state = after
                if ref in (TAG, "latest"):
                    break
        require(authorize(env, token) == (op, stage), "Owner approval changed")
        source()
        require(
            target.inventory(token) == state, "Inventory changed during verification"
        )
        if stage == "preflight" and op != "inspect":
            next_manifest(target, op, state)
            with Path(env["GITHUB_OUTPUT"]).open("a", encoding="ascii") as outputs:
                print("inventory=" + state.fingerprint(), file=outputs)
        if not state.tags:
            return f"Verified private partial overlay: {len(state.versions)} of 4 children, 9 blobs, no tags"
        return (
            "Verified private GHCR overlay " + PIN + " " + ",".join(sorted(state.tags))
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    try:
        print(enroll(args.archive, os.environ, os.environ.pop("GH_TOKEN")))
    except (
        Hold,
        KeyError,
        AttributeError,
        TypeError,
        ValueError,
        OSError,
        subprocess.SubprocessError,
    ) as exc:
        # Never emit response text, grants, package metadata or signed URLs.
        if type(exc) is Hold:
            reason = {
                "Incomplete package inventory": "incomplete package inventory",
                "Require a private, owner-controlled package linked to Fleet": "private package or link mismatch",
                "Anonymous pull not denied": "anonymous grant check failed",
                "Unexpected version count": "version count mismatch",
                "Unexpected package version": "version metadata mismatch",
                "Unexpected package graph": "version graph mismatch",
                "Original package identity changed": "package identity mismatch",
                "Regular base publisher is not paused": "regular publisher active",
                "Registry child inventory differs": "child readback mismatch",
                "Registry manifest unavailable": "manifest unavailable",
                "Missing destination object": "missing blob",
                "Destination blob mismatch": "blob mismatch",
                "Unexpected registry index": "index mismatch",
                "Inventory changed after preflight": "stale inventory",
                "Reviewed predecessor missing or tag already present": "wrong predecessor",
                "Expected independent environment approval": "approval mismatch",
                "Publisher is not running on current main": "stale workflow",
                "GitHub read unavailable": "GitHub read failed",
                "Unapproved overlay write": "write outside approved graph",
                "Registry exchange interrupted. Reconcile before retry": "interrupted exchange",
            }.get(str(exc))
            if reason:
                print("Base recovery: " + reason, flush=True)
        raise SystemExit(
            "Enrollment held. Inspect both registries and owner inventory before another attempt."
        ) from None


if __name__ == "__main__":
    main()
