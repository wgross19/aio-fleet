"""Retire one failed source before any publishing claim, preserving the open window."""

from datetime import date, datetime, time, timedelta
from hashlib import sha256

from aio_fleet import production_publish as publish
from aio_fleet import release_chain as chain
from aio_fleet import release_controller as control
from aio_fleet import release_listing as listing
from aio_fleet import release_origin as origin
from aio_fleet.daily_release import EASTERN
from aio_fleet.journal import transaction
from aio_fleet.nightly import discover
from aio_fleet.promotion import Hold, immutable_tags
from aio_fleet.qualified_transfer import digest
from aio_fleet.release_ledger import (
    RETIREMENT,
    UNBOUND_GBRAIN,
    unbound_gbrain,
    validate_retired,
)
from aio_fleet.upstream import http_json

# One failed, never published source. The stable .881 release joined the
# frozen Eastern window after reservation. Neither plan may drift again.
FAILED_GBRAIN = "3760d7bcfbdf29262ab0bf6e8ef7eff3247b7900193e96b3ffc65ce2ba407a4e"
ORIGINAL_PLAN = "d1e2f688978c59bc983fc7eb940ed956db43053a77bf82925bb4603ff7503d03"
REVIEWED_PLAN = "deaba6cdc0155a8255531ad123ba14220ea1bb56819d7f09e436136099238516"
ORIGINAL_HEAD = "8d5445a5035531d19128951b25b540c719af7ca4"
ORIGINAL_SOURCE = "8d4b64df00f650bfe3f04259729ff0767fcf910e"
ORIGINAL_SNAPSHOT = "990afaa70254b64317f70e61a14cd311586ebd1c985bcbf51acf46a54254be9b"
ORIGINAL_POLICY = "395245f4a7419cb17a94f50f7a2c679937fbc8cf01459f940149e8c94c4b9351"


def _verify_gbrain_window(repo, entry):
    """Reconstruct the reserved plan from the live window and original release."""
    old = entry["plan"]
    if entry["id"] != ORIGINAL_PLAN or transaction(old) != ORIGINAL_PLAN:
        raise Hold("Unexpected GBrain reservation plan")
    start = date.fromisoformat(old["window_start"])
    end = date.fromisoformat(old["window_end"])
    fresh = discover(
        repo, datetime.combine(end, time(12), EASTERN), start - timedelta(days=1)
    )
    fresh.update(window_start=start.isoformat(), window_end=end.isoformat())
    if transaction(fresh) != REVIEWED_PLAN:
        raise Hold("The reviewed GBrain window changed again")

    # Discovery resolves only the winning tag. Independently check the
    # displaced release and ref, then remove exactly the reviewed suffix.
    base = "https://api.github.com/repos/garrytan/gbrain"
    release = http_json(base + "/releases/tags/v0.60.879.0")
    ref = http_json(base + "/git/ref/tags/v0.60.879.0")
    latest = fresh["candidate"]
    if (
        release["id"] != 491668051
        or release["tag_name"] != "v0.60.879.0"
        or not isinstance(release["body"], str)
        or sha256(release["body"].encode()).hexdigest()
        != old["candidate"]["history"][-1]["notes_sha256"]
        or release["draft"] is not False
        or release["prerelease"] is not False
        or ref["ref"] != "refs/tags/v0.60.879.0"
        or ref["object"]["type"] != "commit"
        or latest["tag"] != "v0.60.881.0"
        or latest["history"][-1]["tag"] != latest["tag"]
        or latest["included_tags"][-1] != latest["tag"]
    ):
        raise Hold("Unexpected GBrain release or tag")
    original = dict(
        latest,
        tag=release["tag_name"],
        published_at=datetime.fromisoformat(release["published_at"]).isoformat(),
        upstream_sha=ref["object"]["sha"],
        history=latest["history"][:-1],
        included_tags=latest["included_tags"][:-1],
    )
    if transaction(dict(fresh, candidate=original)) != ORIGINAL_PLAN:
        raise Hold("Original GBrain history or source changed")


def _gbrain_source(ledger, policy, reviewed_head, snapshot):
    repo = ledger.repo
    if (
        repo.github_repo != "wgross19/gbrain-aio"
        or reviewed_head != ORIGINAL_HEAD
        or snapshot != ORIGINAL_SNAPSHOT
        or transaction(policy) != ORIGINAL_POLICY
    ):
        raise Hold("Unexpected GBrain retirement inputs")
    entry, source = publish.source_record(ledger, policy, FAILED_GBRAIN)
    _verify_gbrain_window(repo, entry)
    state = source["state"]
    observed = chain.collect(
        repo,
        entry,
        source["base"],
        state["source_pr"]["number"],
        state["release_pr"]["number"],
    )
    if state["main_sha"] != ORIGINAL_SOURCE or transaction(observed) != transaction(
        state
    ):
        raise Hold("Signed source, checks or catalog changed")
    origin.validate(repo, source)
    return source


def unpublished(repo, entry, source):
    """Require public read access and affirmative absence at every destination."""
    state = source["state"]
    expected = listing.expected(repo, entry, state)
    root = "/repos/" + repo.github_repo
    floor = source["floor"]
    prior = listing.reader("GET", root + "/releases/tags/" + floor)
    tag = listing.reader("GET", root + "/git/ref/tags/" + floor)
    if (
        prior["tag_name"] != floor
        or prior["draft"] is not False
        or prior["prerelease"] is not False
        or tag["ref"] != "refs/tags/" + floor
        or listing.release(repo, expected, create=False) is not None
    ):
        raise Hold("Missing public floor or existing GitHub release")

    client = origin.Anonymous(repo.name)
    for image in ("docker.io/" + client.images[0], client.images[1]):
        latest = client.read(image + ":latest")
        if not latest or digest(latest) != source["indexes"]["latest"]:
            raise Hold("Public latest moved or unavailable")
        for name in immutable_tags(state):
            if client.read(image + ":" + name) is not None:
                raise Hold("Release tag already visible on " + image)


def _before_source(ledger, policy, fleet, key, reviewed_head):
    repo, data = ledger.repo, ledger.data
    active = data["active"]
    base = active["origin"]["base"]
    review = {
        "reason": "failed-before-source",
        "repo": repo.github_repo,
        "reservation": key,
        "version": active["claim"]["version"],
        "floor": data["floor"],
        "source": base,
        "base": base,
        "ledger": reviewed_head,
        "snapshot": transaction({k: v for k, v in data.items() if k != "writer"}),
        "policy": transaction(policy),
        "fleet": fleet,
    }
    if (
        repo.name != "gbrain-aio"
        or not unbound_gbrain(review)
        or active["image"] is not None
        or active["verified"] != []
        or data["last"]["records"]["source"]["state"]["main_sha"] != base
    ):
        raise Hold("Unexpected pre-source retirement inputs")

    # Repeat the read-only source preflight, including upstream and both registries.
    control.inspect(ledger, policy, "source-pr", key, None, None)
    root = "/repos/" + repo.github_repo
    for phase in ("source", "release"):
        name = control.api.branch(key, phase)
        if (
            listing.reader("GET", root + "/git/ref/heads/" + name, missing=True)
            is not None
            or listing.reader("GET", root + "/pulls?state=all&head=wgross19:" + name)
            != []
        ):
            raise Hold("Existing proposal for unbound reservation")

    floor, version = data["floor"], review["version"]
    tag = listing.reader("GET", root + "/git/ref/tags/" + floor)
    prior = listing.reader("GET", root + "/releases/tags/" + floor)
    if (
        tag["ref"] != "refs/tags/" + floor
        or tag["object"]["type"] != "commit"
        or tag["object"]["sha"] != base
        or prior["tag_name"] != floor
        or prior["draft"] is not False
        or prior["prerelease"] is not False
        or listing.reader("GET", root + "/git/ref/tags/" + version, missing=True)
        is not None
        or listing.reader("GET", root + "/releases/tags/" + version, missing=True)
        is not None
    ):
        raise Hold("Changed floor or published proposal")

    # No new commit exists. The SHA tag belongs to the released .881 image.
    client = origin.Anonymous(repo.name)
    for image in ("docker.io/" + client.images[0], client.images[1]):
        for name in ("latest", "sha-" + base):
            index = client.read(image + ":" + name)
            if not index or digest(index) != active["origin"]["indexes"]["latest"]:
                raise Hold("Published GBrain image changed")
        for name in (version, version.rpartition("-aio.")[0]):
            if client.read(image + ":" + name) is not None:
                raise Hold("Proposed image already published")
    return review


def _review(ledger, policy, fleet, key, reviewed_head):
    repo, data = ledger.repo, ledger.data
    active = data.get("active")
    validate_retired(data)
    if key == UNBOUND_GBRAIN["reservation"]:
        if (
            not isinstance(active, dict)
            or active.get("id") != key
            or set(active) != {"claim", "id", "image", "origin", "verified"}
            or data["repo"] != repo.github_repo
            or policy["channels"][repo.name]["route"] != "sealed"
        ):
            raise Hold("Expected the unbound GBrain reservation")
        return _before_source(ledger, policy, fleet, key, reviewed_head)
    if (
        policy["channels"][repo.name]["route"] != "sealed"
        or data["repo"] != repo.github_repo
        or set(data)
        - {
            "schema",
            "repo",
            "initial",
            "floor",
            "closed",
            "active",
            "writer",
            "last",
            "empty",
            "retired",
        }
        or not isinstance(active, dict)
        or set(active) != {"claim", "id", "image", "origin", "verified", "records"}
        or active["id"] != key
        or active["image"] is not None
        or active["verified"] != []
        or not isinstance(active["records"], dict)
        or set(active["records"]) != {"source"}
    ):
        raise Hold("Retirement requires a source-only reservation")

    claim = active["claim"]
    plan = claim["plan"]
    baseline = origin.current(data)
    if (
        set(claim)
        != {
            "plan_id",
            "plan",
            "slot",
            "version",
            "upstream_sha",
            "closed",
            "origin",
        }
        or data["floor"] != baseline["floor"]
        or active["origin"] != {**baseline, "base": active["origin"]["base"]}
        or date.fromisoformat(plan["window_start"])
        != date.fromisoformat(data["closed"]) + timedelta(days=1)
        or claim["slot"] != plan["candidate"]["slot"]
    ):
        raise Hold("Reservation diverged from the published window")

    # Recollect both signed PRs, four checks, catalog assets and public history.
    snapshot = transaction({k: v for k, v in data.items() if k != "writer"})
    if key == FAILED_GBRAIN:
        source = _gbrain_source(ledger, policy, reviewed_head, snapshot)
    else:
        source = publish.refresh(ledger, policy, key)
    unpublished(repo, control.entry(repo, active, key), source)
    return {
        "reason": RETIREMENT,
        "repo": repo.github_repo,
        "reservation": key,
        "version": claim["version"],
        "floor": data["floor"],
        "source": source["state"]["main_sha"],
        "base": source["base"],
        "ledger": reviewed_head,
        "snapshot": snapshot,
        "policy": transaction(policy),
        "fleet": fleet,
    }


def prepare(ledger, policy, fleet, key):
    if not ledger.head or not ledger.data or ledger.data.get("writer") is not None:
        raise Hold("Retirement requires a separate, unoccupied ledger review")
    return _review(ledger, policy, fleet, key, ledger.head)


def execute(ledger, policy, fleet, run, key, expected):
    review = prepare(ledger, policy, fleet, key)
    if transaction(review) != expected:
        raise Hold("Retirement approval changed")
    live = control.Authority(
        ledger.repo, "control", policy, fleet, run, review["source"]
    )
    live.full()
    with control.claim(ledger, live, "") as owner:
        # The claim advanced the head. Keep the original, fully reconstructible
        # review point and ignore only this new writer identity in the snapshot.
        if _review(ledger, policy, fleet, key, review["ledger"]) != review:
            raise Hold("Retirement evidence changed under ownership")
        live.full()
        owner.check()
        history = ledger.data.get("retired", {})
        if key in history:
            raise Hold("Reservation already retired")
        receipt = {"review": review, "pin": expected, "run": run}
        ledger._save(
            {
                **ledger.data,
                "active": None,
                "retired": {**history, key: receipt},
            }
        )
        owner.check()
    return "Retired unpublished reservation " + key
