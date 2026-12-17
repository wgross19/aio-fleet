"""Retire one failed source before any publishing claim, preserving the open window."""

from datetime import date, timedelta

from aio_fleet import production_publish as publish
from aio_fleet import release_controller as control
from aio_fleet import release_listing as listing
from aio_fleet import release_origin as origin
from aio_fleet.journal import transaction
from aio_fleet.promotion import Hold, immutable_tags
from aio_fleet.qualified_transfer import digest
from aio_fleet.release_ledger import RETIREMENT, validate_retired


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


def _review(ledger, policy, fleet, key, reviewed_head):
    repo, data = ledger.repo, ledger.data
    active = data.get("active")
    validate_retired(data)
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
        "snapshot": transaction({k: v for k, v in data.items() if k != "writer"}),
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
