"""Read exact public channel baselines without executing an image or writing tags."""

import argparse
import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode

from aio_fleet.channel_audit import inspect_channel
from aio_fleet.daily_release import EASTERN
from aio_fleet.image_statements import audit
from aio_fleet.journal import transaction
from aio_fleet.manifest import load_manifest
from aio_fleet.nightly import prior_releases
from aio_fleet.promotion import Hold
from aio_fleet.public_release import DIGEST, VERSION
from aio_fleet.publisher_policy import APPS, destinations, reviewed_text
from aio_fleet.registry_transport import HOSTS, Endpoint, _bytes, _response
from aio_fleet.release_chain import CATALOG, file_at, github, tip, tree
from aio_fleet.sealed_transfer import _unique
from aio_fleet.upstream import http_json


class Anonymous:
    """Never request push scope to inspect a public release or smoke result."""

    def __init__(self, app):
        self.app = app
        self.images = destinations(app)
        self.sessions = {}

    def token(self, host):
        if host not in HOSTS:
            raise Hold("Unexpected registry")
        if host not in self.sessions:
            origin, service, repo = (
                ("auth.docker.io", "registry.docker.io", self.images[0])
                if host == HOSTS[0]
                else (host, host, self.images[1].split("/", 1)[1])
            )
            query = urlencode(
                {"service": service, "scope": "repository:" + repo + ":pull"}
            )
            with _response(origin, "GET", "/token?" + query, {}) as response:
                if response.status != 200:
                    raise Hold("Anonymous registry access refused")
                token = json.loads(_bytes(response, 65536))["token"]
            if not re.fullmatch("[a-zA-Z0-9_./+=:-]+", token):
                raise Hold("Invalid public registry response")
            self.sessions[host] = token
        return self.sessions[host]

    def read(self, ref):
        name, _, tag = ref.rpartition(":")
        if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}", tag):
            raise Hold("Expected public tag")
        if name == "docker.io/" + self.images[0]:
            host, path = HOSTS[0], self.images[0]
        elif name == self.images[1]:
            host, path = HOSTS[1], name.split("/", 1)[1]
        else:
            raise Hold("Unexpected public destination")
        return Endpoint(host, path, self, lambda: False).read(tag)


def observe_history(repo):
    """Verify both formal releases plus separately pinned manual publication."""
    main = tip(CATALOG)
    _, files = tree(CATALOG, main, http_json)
    rows = json.loads(
        file_at(CATALOG, files, "docs/image-observations.json", http_json),
        object_pairs_hook=_unique,
    )
    legacy = json.loads(
        reviewed_text("docs/legacy-channels.json"), object_pairs_hook=_unique
    ).get(repo.name)
    versions = prior_releases(repo)
    report = inspect_channel(repo, versions, rows, Anonymous(repo.name).read, legacy)
    return main, legacy, versions, report


def initial(repo):
    """Anchor bootstrap in the public inventory and its provenance."""
    main, legacy, versions, report = observe_history(repo)
    statements = audit(repo, report, legacy)
    history = dict(report["platforms"])
    if legacy:
        history[legacy["source_tag"]] = legacy["platforms"]
    if set(statements) != set(history):
        raise Hold("Missing historic provenance")
    shipped = http_json(github(repo.github_repo) + "/releases/tags/" + versions[0])
    published = datetime.fromisoformat(shipped["published_at"])
    if not published.tzinfo or versions != prior_releases(repo) or tip(CATALOG) != main:
        raise Hold("History changed during observation")
    indexes = next(iter(report["manifests"].values()))
    return {
        "app": repo.name,
        "floor": versions[0],
        "versions": versions,
        # Include later upstream releases from the date of the last shipment.
        "closed": (
            published.astimezone(EASTERN).date() - timedelta(days=1)
        ).isoformat(),
        "history": history,
        "indexes": indexes,
        "previous": dict.fromkeys(("dockerhub", "ghcr"), indexes["latest"]),
        "statements": transaction(statements),
    }


def current(data):
    """Roll the verified pair forward without relying on a static catalog report."""
    if "last" not in data:
        return data["initial"]
    last = data["last"]
    image = last["image"]
    source = last["records"]["source"]
    version = last["claim"]["version"]
    previous = last["claim"]["plan"]["previous"][0]
    if (
        version != data["floor"]
        or not VERSION.fullmatch(previous)
        or version == previous
        or not DIGEST.fullmatch(image["index"])
        or not last["records"]["listing"]
    ):
        raise Hold("Prior release was not closed")
    return {
        "floor": version,
        "versions": [version, previous],
        "history": {version: image["platforms"], previous: source["history"][previous]},
        "indexes": {
            version: image["index"],
            "latest": image["index"],
            previous: source["indexes"][previous],
        },
        "previous": dict.fromkeys(("ghcr", "dockerhub"), image["index"]),
    }


def validate(repo, origin, *, read=None):
    if (
        origin["versions"] != prior_releases(repo)
        or origin["floor"] != origin["versions"][0]
    ):
        raise Hold("Published floor changed")
    legacy = list(set(origin["history"]) - set(origin["versions"]))
    if len(legacy) > 1:
        raise Hold("Ambiguous manual history")
    manual = None
    if legacy:
        tag = legacy[0]
        manual = {
            "source_tag": tag,
            "index": origin["indexes"][tag],
            "platforms": origin["history"][tag],
            "newest_release": origin["floor"],
        }
    rows = [
        {
            "app": repo.name,
            "version": v,
            "arch": p.split("/")[1],
            "dockerhub": pin,
            "ghcr": pin,
            "matched": True,
        }
        for v in origin["versions"]
        for p, pin in origin["history"][v].items()
    ]
    report = inspect_channel(
        repo, origin["versions"], rows, read or Anonymous(repo.name).read, manual
    )
    if any(
        values != origin["indexes"] for values in report["manifests"].values()
    ) or origin["previous"] != dict.fromkeys(
        ("dockerhub", "ghcr"), origin["indexes"]["latest"]
    ):
        raise Hold("Frozen stable channel changed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", choices=APPS)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    repo = load_manifest(Path("fleet.yml")).repo(args.app)
    result = initial(repo)
    with args.out.open("x") as out:
        print(json.dumps(result, indent=2, sort_keys=True), file=out)
    print("Observed floor", result["floor"], "activation pin", transaction(result))
