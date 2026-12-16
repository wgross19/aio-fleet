"""Observe public pulls and the Fleet read-only identity. Never request push."""

import base64
import json
import os
import re
from urllib.parse import urlencode

from aio_fleet.base_transfer import BASELINE, PREVIOUS
from aio_fleet.promotion import Hold
from aio_fleet.publisher_policy import APPS
from aio_fleet.qualified_transfer import digest
from aio_fleet.registry_transport import ACCEPT, HOSTS, _bytes, _response
from aio_fleet.release_gate import READINESS, check_context, check_root

TARGETS = {"aio-base": ("latest", BASELINE), **dict.fromkeys(APPS, ("latest",))}
API = "api.github.com"


def github(path, token):
    if not path.startswith("/") or path.startswith("//"):
        raise Hold("Unexpected GitHub request")
    headers = {
        "Authorization": "Bearer " + token,
        "User-Agent": "aio-fleet",
        "Accept": "application/vnd.github+json",
    }
    with _response(API, "GET", path, headers) as response:
        if response.status != 200:
            raise Hold("GitHub read unavailable")
        return json.loads(_bytes(response))


def pull(app, tag, host, token=None):
    if (
        tag not in TARGETS.get(app, ())
        or host not in HOSTS
        or token is not None
        and (not token or host != HOSTS[1])
    ):
        raise Hold("Unexpected read target")
    docker = host == HOSTS[0]
    path = ("dub19/" if docker else "wgross19/") + app
    query = urlencode(
        {
            "service": "registry.docker.io" if docker else host,
            "scope": "repository:" + path + ":pull",
        }
    )
    headers = {}
    if token:
        auth = base64.b64encode(("wgross19:" + token).encode()).decode()
        headers["Authorization"] = "Basic " + auth
    with _response(
        "auth.docker.io" if docker else host, "GET", "/token?" + query, headers
    ) as r:
        if r.status != 200:
            raise Hold("Read token unavailable")
        grant = json.loads(_bytes(r, 65536))["token"]
        if not isinstance(grant, str) or not re.fullmatch("[a-zA-Z0-9_./+=:-]+", grant):
            raise Hold("Unexpected grant")
    with _response(
        host,
        "GET",
        "/v2/" + path + "/manifests/" + tag,
        {"Accept": ACCEPT, "Authorization": "Bearer " + grant},
    ) as r:
        if r.status != 200:
            raise Hold("Manifest unavailable")
        body = _bytes(r)
        pin = digest(body)
        if not body or r.getheader("Docker-Content-Digest") not in (None, pin):
            raise Hold("Manifest identity changed")
        if json.loads(body)["schemaVersion"] != 2:
            raise Hold("Invalid manifest")
        return pin


def observe(secret):
    def attempt(fn, *args):
        try:
            return fn(*args)
        except (Hold, KeyError, TypeError, ValueError):
            # No exception text, raw tokens, signed URLs, private metadata
            # or nonpublic image digests in this public Actions log.
            return None

    report = {}
    for name, tags in TARGETS.items():
        meta = attempt(github, "/users/wgross19/packages/container/" + name, secret)
        visible = (
            isinstance(meta, dict)
            and meta.get("name") == name
            and meta.get("visibility") == "public"
            and meta.get("package_type") == "container"
            and isinstance(meta.get("owner"), dict)
            and meta["owner"].get("login") == "wgross19"
        )
        for tag in tags:
            hub = attempt(pull, name, tag, HOSTS[0])
            public = attempt(pull, name, tag, HOSTS[1])
            fleet = attempt(pull, name, tag, HOSTS[1], secret)
            matched = hub is not None and hub == public == fleet
            pinned = name != "aio-base" or hub == PREVIOUS
            report[name + ":" + tag] = {
                "docker_public": bool(hub),
                "ghcr_public": bool(public),
                "fleet_read": bool(fleet),
                "public_metadata": visible,
                "identical": matched,
                "public_digest": hub if matched and visible else None,
                "result": "reads-verified"
                if matched and pinned and visible
                else "hold",
            }
    return {"targets": report, "write_access": "untested"}


def main():
    check_root()
    token = os.environ["GH_TOKEN"]
    if not token:
        raise Hold("Missing workflow identity")

    def read(url):
        prefix = "https://" + API + "/repos/wgross19/aio-fleet/"
        if not url.startswith(prefix):
            raise Hold("Unapproved run identity endpoint")
        return github(url.removeprefix("https://" + API), token)

    check_context(READINESS, os.environ, read)
    report = observe(token)
    check_context(READINESS, os.environ, read)
    print("Registry observations", json.dumps(report, sort_keys=True))
    if any(row["result"] == "hold" for row in report["targets"].values()):
        print(
            "::warning::A registry read or identity check is unresolved. Hold publication."
        )
    print("Read observation only. No package write scope requested or verified.")


if __name__ == "__main__":
    main()
