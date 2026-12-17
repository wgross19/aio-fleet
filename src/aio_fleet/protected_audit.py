"""Audit the public channel independently of the app checkout and pending edits."""

import hashlib
import json
from contextlib import redirect_stdout
from io import StringIO
from types import SimpleNamespace

from aio_fleet import release_chain as chain
from aio_fleet import release_listing as listing
from aio_fleet import release_origin as origin
from aio_fleet import release_readback as readback
from aio_fleet.journal import transaction
from aio_fleet.promotion import Hold, immutable_tags
from aio_fleet.publisher_policy import AUDIT_FAILURE, _policy_text, destinations
from aio_fleet.release_controller import entry
from aio_fleet.release_ledger import validate_retired
from aio_fleet.sealed_transfer import _unique
from aio_fleet.upstream import http_json

FLEET = "wgross19/aio-fleet"


def _ref(repository, ref):
    row = http_json(chain.github(repository) + "/git/ref/" + ref)
    if row["ref"] != "refs/" + ref or row["object"]["type"] != "commit":
        raise Hold("Unexpected channel reference")
    return chain.oid(row["object"]["sha"])


def _ledger(repo, head, activation):
    """Read one immutable snapshot. Never fetch into the operator's checkout."""
    _, files = chain.tree(FLEET, head, http_json)
    if set(files) != {"release.json"}:
        raise Hold("Unexpected channel ledger tree")
    data = json.loads(
        chain.file_at(FLEET, files, "release.json", http_json),
        object_pairs_hook=_unique,
    )
    if (
        type(data["schema"]) is not int
        or data["schema"] != 1
        or data["repo"] != repo.github_repo
        or data["initial"]["app"] != repo.name
        or transaction(data["initial"]) != activation
        or data.get("writer") is not None
    ):
        raise Hold("Unverified or busy release ledger")
    validate_retired(data)
    return data


def _github(method, path, **kwargs):
    if method != "GET":
        raise Hold("Read-only release audit")
    return http_json("https://api.github.com" + path)


def _delivery(repo, doc, data, record, *, closed):
    # Reuse the distribution verifier on the complete retained reservation. An
    # app's main may have advanced since close, so do not require today's HEAD.
    ledger = SimpleNamespace(repo=repo, data={**data, "active": record})
    item = readback.subject(ledger, doc, record["id"])
    records = record["records"]
    if closed or "listing" in records:
        proof = records["listing"]
        if (
            not proof.get("catalog")
            or not proof.get("feed")
            or not records.get("github_release")
        ):
            raise Hold("Incomplete public listing")
    if "github_release" in records:
        smoke = records["smoke"]
        wanted = listing.expected(
            repo, entry(repo, record, record["id"]), records["source"]["state"]
        )
        if (
            smoke["subject"] != transaction(item)
            or smoke["run"]["path"] != listing.SMOKE
            or smoke["run"]["attempt"] != 1
            or set(smoke["receipts"])
            != {
                r + "-" + p.split("/")[1]
                for r in readback.REGISTRIES
                for p in item["platforms"]
            }
            or listing.release(repo, wanted, call=_github) != records["github_release"]
        ):
            raise Hold("Recorded smoke or GitHub release differs")
    return item


def _snapshot(repo, doc, head):
    data = _ledger(repo, head, doc["channels"][repo.name]["activation"])
    current = origin.current(data)
    if current["floor"] != data["floor"]:
        raise Hold("Ledger and published floor disagree")
    active = data["active"]
    if active is not None:
        entry(repo, active, active["id"])
        if active["origin"] != {**current, "base": active["origin"]["base"]}:
            raise Hold("Reservation has a different public baseline")
        records = active.get("records", {})
        if "distribution" in records:
            item = _delivery(repo, doc, data, active, closed=False)
            for registry in readback.REGISTRIES:
                readback.observe(repo, item, registry)
            published = "github_release" in records
            versions = (
                [item["version"], current["floor"]]
                if published
                else current["versions"]
            )
            if origin.prior_releases(repo) != versions:
                raise Hold("GitHub release history changed during distribution")
            return {
                "sha": item["source"],
                "tags": item["tags"],
                "index": item["index"],
                "version": item["version"],
                "release": versions[0],
                "delivery": "released" if published else "awaiting-release",
            }
        if (
            active["image"] is not None
            or active["verified"]
            or set(records) - {"source", "build", "evidence"}
        ):
            raise Hold("Incomplete or withdrawn public distribution")
    # A reservation, PR, bound source or unpublished build is not a shipment.
    origin.validate(repo, current)
    row = _aliases(repo, current["floor"], current["indexes"])
    if "last" in data:
        item = _delivery(repo, doc, data, data["last"], closed=True)
        if (item["version"], item["source"], item["index"]) != (
            row["version"],
            row["sha"],
            row["index"],
        ):
            raise Hold("Last release and public channel disagree")
    return row


def _aliases(repo, version, indexes):
    source = _ref(repo.github_repo, "tags/" + version)
    _, sha_tag, upstream = immutable_tags({"version": version, "main_sha": source})
    expected = indexes[version]
    reader = origin.Anonymous(repo.name)
    first, second = destinations(repo.name)
    for image in ("docker.io/" + first, second):
        for tag in (sha_tag, upstream):
            raw = reader.read(image + ":" + tag)
            if not raw or "sha256:" + hashlib.sha256(raw).hexdigest() != expected:
                raise Hold("Published source or upstream alias changed")
    manual = [tag for tag in indexes if tag.startswith("sha-")]
    if manual:
        source = chain.oid(manual[0][4:])
    tags = list(dict.fromkeys([*indexes, sha_tag, upstream]))
    if sha_tag != "sha-" + _ref(repo.github_repo, "tags/" + version):
        raise Hold("Release tag changed during audit")
    return {
        "sha": source,
        "tags": tags,
        "index": indexes["latest"],
        "version": "" if manual else version,
        "release": version,
        "delivery": "manual" if manual else "released",
    }


def _published(repo):
    docker, _ = destinations(repo.name)
    if (
        repo.github_repo != "wgross19/" + repo.name
        or repo.image_name != docker
        or repo.raw.get("public") is not True
        or repo.raw.get("catalog_published") is not True
    ):
        raise Hold("Unexpected public channel")
    doc = json.loads(_policy_text(), object_pairs_hook=_unique)
    channel = doc["channels"][repo.name]
    if channel == {"route": "hold"}:
        catalog, legacy, versions, report = origin.observe_history(repo)
        row = _aliases(repo, versions[0], report["manifests"]["docker.io/" + docker])
        if (
            not legacy
            or row["delivery"] != "manual"
            or origin.prior_releases(repo) != versions
            or chain.tip(chain.CATALOG) != catalog
        ):
            raise Hold("Unconfirmed held channel")
        return row
    if channel["route"] != "sealed":
        raise Hold("Not a protected release channel")
    branch = "heads/factory-release-" + repo.name
    head = _ref(FLEET, branch)
    result = _snapshot(repo, doc, head)
    if head != _ref(FLEET, branch):
        raise Hold("Release ledger changed during audit")
    return result


def audit(repo):
    row = {
        "repo": repo.name,
        "component": "aio",
        "sha": "",
        "dockerhub": [],
        "ghcr": [],
        "failures": [],
    }
    try:
        # The inventory CLI prints each observed digest. Keep JSON output clean.
        with redirect_stdout(StringIO()):
            result = _published(repo)
        first, second = destinations(repo.name)
        tags = result.pop("tags")
        row.update(
            **result,
            dockerhub=[first + ":" + tag for tag in tags],
            ghcr=[second + ":" + tag for tag in tags],
        )
    except Exception as exc:
        # HTTP errors can include headers or response bodies.
        detail = str(exc) if isinstance(exc, Hold) else type(exc).__name__
        row["failures"].append(AUDIT_FAILURE + detail)
    return row
