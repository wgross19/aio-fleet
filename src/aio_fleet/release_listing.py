"""Publish release metadata only after public smoke. Close only after served CA proof."""

import os
from datetime import datetime

from aio_fleet import production_publish as publish
from aio_fleet import release_api as api
from aio_fleet import release_catalog as catalog
from aio_fleet import release_chain as chain
from aio_fleet import release_controller as control
from aio_fleet import release_feed as feed
from aio_fleet import release_readback as public
from aio_fleet import source_evidence as source
from aio_fleet.hosted_receipts import positive
from aio_fleet.journal import transaction
from aio_fleet.nightly import prior_releases
from aio_fleet.promotion import Hold
from aio_fleet.qualified_transfer import digest
from aio_fleet.release_gate import SMOKE

OPERATIONS = {"release", "catalog-pr", "merge-catalog", "finish"}


def current(repo, read=chain.http_json):
    """Independently inspect existing listings without reserving or approving."""
    head = chain.tip(chain.CATALOG, read)
    catalog.protection(head, read)
    push = catalog.check(head, "push", "main", read)
    _, files = chain.tree(chain.CATALOG, head, read)
    assets = {}
    last = []
    for path in repo.raw["catalog_assets"]:
        name = path["target"]
        assets[name] = chain.file_at(chain.CATALOG, files, name, read)
        changes = read(
            catalog.ROOT + "/commits?sha=" + head + "&path=" + name + "&per_page=1"
        )
        if len(changes) != 1:
            raise Hold("Unverified template or icon history")
        last.append(datetime.fromisoformat(changes[0]["commit"]["committer"]["date"]))
    result = feed.verify(repo, assets, max(last).isoformat())
    if chain.tip(chain.CATALOG, read) != head:
        raise Hold("Catalog changed during observation")
    return {"push": push, "feed": result}


def expected(repo, entry, state):
    version = chain.validate(repo, entry)
    if version != state["version"]:
        raise Hold("Release version changed")
    return {
        "name": version,
        "tag_name": version,
        "target_commitish": chain.oid(state["main_sha"]),
        "draft": False,
        "prerelease": False,
        "body": chain.notes(repo, entry)
        + "\n\n[Complete changelog](https://github.com/"
        + repo.github_repo
        + "/blob/"
        + state["main_sha"]
        + "/CHANGELOG.md)",
    }


def reader(method, path, **kwargs):
    if method != "GET":
        raise Hold("Public observation is read-only")
    return api.request(os.environ["GH_TOKEN"], method, path, **kwargs)


def release(repo, wanted, call=reader, *, create=False):
    """An unknown response is recoverable only by exact tag and release readback."""
    chain.github(repo.github_repo)
    root = "/repos/" + repo.github_repo
    version = wanted["tag_name"]

    def tag():
        ref = call("GET", root + "/git/ref/tags/" + version, missing=True)
        if ref is not None and (
            ref["ref"] != "refs/tags/" + version
            or ref["object"]["type"] != "commit"
            or ref["object"]["sha"] != wanted["target_commitish"]
        ):
            raise Hold("Existing release tag points elsewhere")
        return ref

    current = tag()
    published = call("GET", root + "/releases/tags/" + version, missing=True)
    if published is None:
        if current is not None:
            raise Hold("Tag without an independently verified public release")
        if not create:
            return None
        if chain.tip(repo.github_repo) != wanted["target_commitish"]:
            raise Hold("Release main changed before tagging")
        result = call(
            "POST",
            root + "/releases",
            {**wanted, "generate_release_notes": False, "make_latest": "true"},
        )
        observed = release(repo, wanted, call)
        if observed is None or observed["id"] != result["id"]:
            raise Hold("Release response unconfirmed")
        return observed
    if (
        current is None
        or any(published[k] != v for k, v in wanted.items())
        or published["prerelease"] is not False
        or published["draft"] is not False
        or not source.bot(published["author"])
        or published["html_url"]
        != "https://github.com/" + repo.github_repo + "/releases/tag/" + version
        or not datetime.fromisoformat(published["published_at"]).tzinfo
        or published["assets"]
    ):
        raise Hold("Public release does not match the approved commit or notes")
    latest = call("GET", root + "/releases/latest")
    if (
        latest["id"] != published["id"]
        or latest["tag_name"] != version
        or tag() != current
    ):
        raise Hold("Latest release or tag changed")
    return {
        "id": positive(published["id"]),
        "tag": version,
        "source": wanted["target_commitish"],
        "notes": digest(wanted["body"].encode()),
        "published_at": published["published_at"],
    }


def verified_smoke(ledger, doc, key):
    item = public.live(ledger, doc, key)
    record = ledger.data["active"]["records"].get("smoke")
    required = {
        r + "-" + p.split("/")[1] for r in public.REGISTRIES for p in item["platforms"]
    }
    if (
        not record
        or record["subject"] != transaction(item)
        or record["run"]["path"] != SMOKE
        or record["run"]["attempt"] != 1
        or set(record["receipts"]) != required
    ):
        raise Hold("Verify public native pulls before proposing a release")
    return item


def listing(repo, state, key, number):
    merged = catalog.inspect(repo, state, key, number, merged=True)
    served = feed.verify(
        repo, chain.assets(repo, state["main_sha"]), merged["merged_at"]
    )
    return {"catalog": merged, "feed": served}


def pin(op, prepared):
    # The feed is republished independently while the operator reviews a dispatch.
    # Require the same verified public fields and a fresh post-merge timestamp.
    if op == "finish":
        prepared = {
            **prepared,
            "feed": {k: v for k, v in prepared["feed"].items() if k != "updated"},
        }
    return transaction(prepared)


def prepare(ledger, doc, req):
    repo = ledger.repo
    item = verified_smoke(ledger, doc, req.key)
    entry, record = publish.source_record(ledger, doc, req.key)
    state = record["state"]
    records = ledger.data["active"]["records"]
    wanted = expected(repo, entry, state)
    actual = release(repo, wanted)
    if req.op == "release":
        if "github_release" in records:
            raise Hold("Release is already recorded")
        if actual is None:
            publish.refresh(ledger, doc, req.key)
        return {"existing": actual, "expected": wanted}
    if (
        actual is None
        or actual != records.get("github_release")
        or prior_releases(repo) != [item["version"], record["floor"]]
    ):
        raise Hold("Public release or previous shipment differs from the approved pair")
    if req.op == "catalog-pr":
        base = chain.tip(chain.CATALOG)
        catalog.protection(base)
        changes = catalog.edits(repo, state, base)
        return {"base": base, "changes": {k: digest(v) for k, v in changes.items()}}
    if req.op == "merge-catalog":
        return catalog.inspect(repo, state, req.key, req.catalog)
    if req.op != "finish":
        raise Hold("Unexpected listing operation")
    return listing(repo, state, req.key, req.catalog)


def complete(ledger, doc, req, owner, approved):
    """Survive a crash after binding the listing but before advancing the floor."""
    records = ledger.data["active"]["records"]
    recorded = records.get("listing")
    if recorded:
        if (
            pin("finish", recorded) != pin("finish", approved)
            or approved["feed"]["updated"] < recorded["feed"]["updated"]
        ):
            raise Hold("Final listing changed after interruption")
    else:
        owner.bind(req.key, "listing", approved)
    state = public.distributed(ledger, doc, req.key)
    public.live(ledger, doc, req.key)
    owner.check()
    ledger.close(
        req.key,
        {
            **state,
            "published_smoke": "verified",
            "github_release": "verified",
            "catalog_merge": "verified",
            "ca_feed": "verified",
        },
    )
    owner.check()
    return "Verified public release and CA listing for " + state["version"]


def execute(ledger, doc, fleet, run, req, approved):
    repo = ledger.repo
    key = req.key
    item = public.subject(ledger, doc, key)
    live = control.Authority(repo, "control", doc, fleet, run, item["source"])
    with control.claim(ledger, live, req.recover) as owner:
        prepared = prepare(ledger, doc, req)
        if pin(req.op, prepared) != approved:
            raise Hold("Review no longer matches release or catalog")
        live.full()
        owner.check()
        state = ledger.data["active"]["records"]["source"]["state"]
        if req.op == "finish":
            return complete(ledger, doc, req, owner, prepared)
        if req.op == "release":
            if prepared["existing"] is None:
                with api.editor(
                    repo.github_repo, owner.check, release_only=True
                ) as call:
                    release(repo, prepared["expected"], call, create=True)
            result = release(repo, prepared["expected"])
            if not result or (prepared["existing"] and result != prepared["existing"]):
                raise Hold("Release changed during public readback")
            owner.bind(key, "github_release", result)
            return "Verified public GitHub release " + result["tag"]
        if req.op not in {"catalog-pr", "merge-catalog"}:
            raise Hold("No catalog write requested")
        with api.editor(chain.CATALOG, owner.check) as call:
            if req.op == "catalog-pr":
                number, head = catalog.create(repo, state, key, call, prepared)
                return f"Prepared {chain.CATALOG} PR #{number} at {head}"
            sha = api.merge(
                chain.CATALOG,
                prepared,
                catalog.branch_key(key, prepared["base"]),
                "catalog",
                call,
                catalog.title(repo, state),
            )
            return (
                "Catalog merged at "
                + sha
                + ". Wait for push validation and the primary CA feed."
            )
