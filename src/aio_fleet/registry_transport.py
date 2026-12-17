"""A synchronous OCI publisher for verified layouts only.

No Docker configuration, subprocesses, builds, arbitrary repositories or tag
arguments. The long-lived credentials go only to fixed token issuers. A
registry never receives the parent PAT or the GitHub workflow token.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import re
import time
from contextlib import contextmanager
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit

from aio_fleet.evidence_store import BLOCK
from aio_fleet.image_statements import LIMIT
from aio_fleet.promotion import Hold, immutable_tags
from aio_fleet.public_release import DIGEST
from aio_fleet.publisher_policy import destinations
from aio_fleet.publisher_probe import require_repo, scoped_token, verified_owner
from aio_fleet.qualified_transfer import INDEX, digest

MANIFEST = "application/vnd.oci.image.manifest.v1+json"
ACCEPT = f"{INDEX}, {MANIFEST}, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.docker.distribution.manifest.v2+json"
HOSTS = ("registry-1.docker.io", "ghcr.io")
LOCAL = ("127.0.0.1:5111", "127.0.0.1:5112")
CDN = {
    HOSTS[0]: re.compile(
        r"production\.cloudflare\.docker\.com|production\.cloudfront\.docker\.com"
        r"|docker-images-prod\.[a-z0-9]+\.r2\.cloudflarestorage\.com"
        r"|docker-images-prod\.s3\.dualstack\.us-east-1\.amazonaws\.com"
    ),
    HOSTS[1]: re.compile(
        r"pkg-containers\.githubusercontent\.com|objects\.githubusercontent\.com"
    ),
}


def upload_session_path(origin, suffix):
    """Match the path relative to the already pinned registry repository."""
    if re.fullmatch(r"blobs/uploads/[A-Za-z0-9_-]+", suffix):
        return True
    if origin != "https://ghcr.io":
        return False
    # GHCR issues both UUIDs and dotted identifiers such as <shard>.<uuid>.
    # Keep the returned ID opaque and confined to one unescaped path segment.
    if re.fullmatch(r"blobs/uploads?/[A-Za-z0-9_~-]+(?:\.[A-Za-z0-9_~-]+)+", suffix):
        return True
    return bool(
        re.fullmatch(
            r"blobs/upload/[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}",
            suffix,
        )
    )


def _upload_url(origin, start, location, key):
    if (
        not location
        or not location.isascii()
        or any(not 33 <= ord(c) < 127 for c in location)
    ):
        raise Hold("Missing upload session")
    if (
        not start.endswith("/blobs/uploads/")
        or location.startswith("//")
        or "#" in location
        or "\\" in location
        or any(p in (".", "..") for p in location.partition("?")[0].split("/"))
    ):
        raise Hold("Unexpected upload location")
    url = urlsplit(urljoin(origin + start, location))
    prefix = start.removesuffix("blobs/uploads/")
    # A server must supply a session inside this repository. Neither a
    # redirect nor a supplied terminal digest may choose the destination.
    if url.scheme + "://" + url.netloc != origin or not url.path.startswith(prefix):
        raise Hold("Upload origin or repository changed")
    if not upload_session_path(origin, url.path[len(prefix) :]):
        raise Hold("Unexpected upload session path")
    if any(
        k.lower() == "digest" for k, _ in parse_qsl(url.query, keep_blank_values=True)
    ):
        raise Hold("Upload session supplied a digest")
    return url.path + "?" + (url.query + "&" if url.query else "") + "digest=" + key


@contextmanager
def _response(host, method, path, headers, body=None):
    if host in LOCAL:
        client = http.client.HTTPConnection(host, timeout=180)
    else:
        client = http.client.HTTPSConnection(host, timeout=180)
    try:
        client.request(method, path, body, headers)
        yield client.getresponse()
    except (OSError, http.client.HTTPException, ValueError):
        # Do not propagate signed URLs, secrets or response bodies.
        raise Hold("Registry exchange interrupted. Reconcile before retry") from None
    finally:
        client.close()


def _bytes(response, limit=LIMIT):
    data = response.read(limit + 1)
    if len(data) > limit:
        raise Hold("Oversized registry response")
    return data


class Grants:
    def __init__(self, app, username, pat, actor, github):
        destinations(app)
        if username != "dub19" or not pat or not github or actor != "wgross19":
            raise Hold("Invalid protected registry identity")
        self.app, self._pat, self._actor, self._github = app, pat, actor, github
        self._cache = {}

    def token(self, host):
        previous = self._cache.get(host)
        now = time.monotonic()
        if previous and now < previous[0]:
            return previous[1]
        if host == HOSTS[0]:
            # A previous grant probe cannot cover rotation or a changed
            # repository. Verify both again with the actual publishing PAT.
            try:
                owner = verified_owner("dub19", self._pat)
                require_repo("dub19", self.app, owner, private=False)
                grant = scoped_token(self.app, self._pat)
                claims = json.loads(
                    base64.urlsafe_b64decode(grant.split(".")[1] + "===")
                )
            except (
                KeyError,
                IndexError,
                OSError,
                RuntimeError,
                ValueError,
                TypeError,
                http.client.HTTPException,
            ):
                raise Hold(
                    "Docker Hub identity or repository grant unavailable"
                ) from None
            lifetime = min(120, int(claims["exp"]) - int(time.time()) - 30)
        elif host == HOSTS[1]:
            auth = base64.b64encode(
                (self._actor + ":" + self._github).encode()
            ).decode()
            q = urlencode(
                {
                    "service": "ghcr.io",
                    "scope": "repository:wgross19/" + self.app + ":pull,push",
                }
            )
            with _response(
                host, "GET", "/token?" + q, {"Authorization": "Basic " + auth}
            ) as response:
                if response.status != 200:
                    raise Hold("GHCR grant refused")
                grant = json.loads(_bytes(response, 65536))["token"]
            if not isinstance(grant, str) or not re.fullmatch(
                r"[a-zA-Z0-9_./+=:-]+", grant
            ):
                raise Hold("Unexpected GHCR grant")
            lifetime = 120
        else:
            raise Hold("Unexpected token audience")
        self._cache[host] = (now + lifetime, grant)
        return grant


class Endpoint:
    def __init__(self, host, path, grants, guard):
        if host in LOCAL and grants is None and path == "factory/approved":
            scheme = "http"
        elif (
            grants is not None
            and host in HOSTS
            and path == ("dub19/" if host == HOSTS[0] else "wgross19/") + grants.app
        ):
            destinations(grants.app)
            scheme = "https"
        else:
            raise Hold("Unapproved distribution endpoint")
        self.host, self.grants, self.guard = host, grants, guard
        self.prefix = "/v2/" + path + "/"
        self.origin = scheme + "://" + host

    def request(self, method, suffix, body=None, **headers):
        if self.grants is not None:
            headers["Authorization"] = "Bearer " + self.grants.token(self.host)
        # A token renewal or opening a blob session may outlive authority.
        # Fence every mutating HTTP request, including the final blob PUT.
        if method in {"POST", "PUT"} and not self.guard():
            raise Hold("Channel authority lost before registry write")
        return _response(self.host, method, self.prefix + suffix, headers, body)

    def read(self, tag):
        with self.request("GET", "manifests/" + tag, Accept=ACCEPT) as r:
            if r.status == 404:
                errors = json.loads(_bytes(r, 65536)).get("errors")
                if errors and all(e.get("code") == "MANIFEST_UNKNOWN" for e in errors):
                    return None
            if r.status != 200:
                raise Hold("Registry manifest unavailable")
            body = _bytes(r)
            if not body or r.getheader("Docker-Content-Digest") not in (
                None,
                digest(body),
            ):
                raise Hold("Incorrect registry digest")
            return body

    def verify_blob(self, path):
        self.verify_object("sha256:" + path.name, path.stat().st_size)

    def verify_object(self, key, expected, *, retain=None):
        if not DIGEST.fullmatch(key) or type(expected) is not int or expected <= 0:
            raise Hold("Malformed remote object identity")

        def compare(r):
            if r.status != 200:
                raise Hold("Missing destination object")
            if retain is not None:
                # ingest bounds the stream, hashes it and publishes by digest only.
                retain.ingest(r, key, expected)
                return
            size = 0
            checksum = hashlib.sha256()
            while block := r.read(BLOCK):
                size += len(block)
                if size > expected:
                    raise Hold("Oversized destination object")
                checksum.update(block)
            if size != expected or checksum.hexdigest() != key[7:]:
                raise Hold("Destination blob mismatch")

        with self.request("GET", "blobs/" + key) as r:
            if r.status not in (302, 307):
                compare(r)
                return
            url = urlsplit(r.getheader("Location") or "")
        if (
            self.host not in CDN
            or url.scheme != "https"
            or not CDN[self.host].fullmatch(url.netloc)
            or url.fragment
        ):
            # Never print a URL, signature, path, port or user information.
            authority = url.hostname or ""
            if url.netloc != authority or not re.fullmatch(
                "[a-z0-9.-]{1,253}", authority
            ):
                authority = "redacted"
            raise Hold(f"Untrusted blob redirect from {self.host} to {authority}")
        # Signed CDN locations must never receive registry credentials.
        with _response(
            url.netloc, "GET", url.path + ("?" + url.query if url.query else ""), {}
        ) as r:
            compare(r)

    def put_blob(self, path):
        key = "sha256:" + path.name
        with self.request("HEAD", "blobs/" + key) as r:
            if r.status == 200:
                return
            if r.status != 404:
                raise Hold("Cannot confirm destination blob status")
        with self.request("POST", "blobs/uploads/", b"") as r:
            if r.status != 202:
                raise Hold("Registry refused upload session")
            location = _upload_url(
                self.origin,
                self.prefix + "blobs/uploads/",
                r.getheader("Location"),
                key,
            )
        headers = {
            "Content-Type": "application/octet-stream",
            "Content-Length": str(path.stat().st_size),
        }
        with (
            path.open("rb") as stream,
            self.request("PUT", location[len(self.prefix) :], stream, **headers) as r,
        ):
            if r.status != 201 or r.getheader("Docker-Content-Digest") not in (
                None,
                key,
            ):
                raise Hold("Unconfirmed blob write")

    def put_manifest(self, name, body, media):
        with self.request(
            "PUT", "manifests/" + name, body, **{"Content-Type": media}
        ) as r:
            if r.status != 201 or r.getheader("Docker-Content-Digest") not in (
                None,
                digest(body),
            ):
                raise Hold("Unconfirmed manifest write")


class Transport:
    """Use the recovered graph and nothing outside it. Recheck immutable and stable reads."""

    def __init__(
        self, layout, raw, targets, state, guard, grants=None, *, rehearsal=True
    ):
        if type(rehearsal) is not bool or rehearsal != (grants is None):
            raise Hold("Invalid registry scope")
        self.rehearsal = rehearsal
        self.guard = guard
        self.source = "retained@" + digest(raw)
        self.raw = raw
        self.tags = (*immutable_tags(state), "latest")
        names = tuple(t.repository for t in targets)
        expected = (
            tuple(h + "/factory/approved" for h in LOCAL)
            if rehearsal
            else destinations(grants.app)
        )
        if names != expected:
            raise Hold("Unexpected publication destinations")
        self.previous = {t.repository: t.previous for t in targets}
        self.endpoints = {}
        for host, name in zip(LOCAL if rehearsal else HOSTS, names, strict=True):
            path = name.partition("/")[2] if rehearsal or host == HOSTS[1] else name
            self.endpoints[name] = Endpoint(host, path, grants, guard)
        self.allowed = {
            name + ":" + tag: (name, tag) for name in names for tag in self.tags
        }
        root = layout / "blobs/sha256"
        self.manifests = {
            d["digest"]: root / d["digest"][7:] for d in json.loads(raw)["manifests"]
        }
        self.blobs = sorted(
            p
            for p in root.iterdir()
            if p.name != self.source.split(":")[-1]
            and "sha256:" + p.name not in self.manifests
        )
        self.checked = set()

    def _check_graph(self, name):
        endpoint = self.endpoints[name]
        if endpoint.read(digest(self.raw)) != self.raw:
            raise Hold("Destination index differs")
        for key, path in self.manifests.items():
            if endpoint.read(key) != path.read_bytes():
                raise Hold("Destination manifest differs")
        for path in self.blobs:
            endpoint.verify_blob(path)
        self.checked.add(name)

    def read(self, ref):
        if ref == self.source:
            return self.raw
        if ref not in self.allowed:
            raise Hold("Unexpected registry read")
        name, tag = self.allowed[ref]
        body = self.endpoints[name].read(tag)
        if body == self.raw and name not in self.checked:
            self._check_graph(name)
        return body

    def copy(self, source, destination):
        if source != self.source or destination not in self.allowed or not self.guard():
            raise Hold("Unapproved distribution")
        name, tag = self.allowed[destination]
        endpoint = self.endpoints[name]
        if tag == "latest" and len(self.checked) != 2:
            raise Hold("Require verified copies before stable promotion")
        if name not in self.checked:
            for path in self.blobs:
                endpoint.put_blob(path)
            for key, path in self.manifests.items():
                endpoint.put_manifest(key, path.read_bytes(), MANIFEST)
        # Do not cross a conflict that appeared during a slow layer upload.
        before = endpoint.read(tag)
        if before == self.raw:
            return
        if tag != "latest" and before is not None:
            raise Hold("Existing immutable tag changed")
        if tag == "latest":
            if before is None or digest(before) != self.previous[name]:
                raise Hold("Stable tag moved during transfer")
            self.checked.discard(name)
        endpoint.put_manifest(tag, self.raw, INDEX)
