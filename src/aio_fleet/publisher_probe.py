"""Manual protected identity check. No app checkout, build or public write."""

import base64
import gzip
import hashlib
import http.client
import io
import json
import os
import re
import secrets
import tarfile
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

PRODUCTION = ("aio-base", "fastcrw-aio", "gbrain-aio", "honcho-aio")
SCRATCH = "aio-fleet-rehearsal"
WORKFLOW = "wgross19/aio-fleet/.github/workflows/publisher-probe.yml@refs/heads/main"
DOCKER = "application/vnd.docker."


def hub(path, *, login=None, bearer=None):
    # One HTTPS host. No redirect following and no HTTP error body in logs.
    connection = http.client.HTTPSConnection("hub.docker.com", timeout=25)
    try:
        headers = {"Accept": "application/json"}
        body = None
        if login is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(login).encode()
        if bearer:
            headers["Authorization"] = "Bearer " + bearer
        connection.request("POST" if body else "GET", path, body, headers)
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError("Hub request refused")
        return json.loads(response.read(1024 * 1024))
    finally:
        connection.close()


def require_repo(owner, name, bearer, *, private):
    info = hub(f"/v2/namespaces/{owner}/repositories/{name}", bearer=bearer)
    permissions = info["permissions"]
    if (
        info["namespace"] != owner
        or info["name"] != name
        or info["is_private"] is not private
        or permissions["read"] is not True
        or permissions["write"] is not True
    ):
        raise ValueError("Unexpected repository identity, visibility or permissions")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fixture(folder, marker):
    """Make a tiny non-executable Docker v2 image without a builder or daemon."""
    folder.mkdir()
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as archive:
        member = tarfile.TarInfo("rehearsal")
        member.size = len(marker)
        member.mode = 0o444
        archive.addfile(member, io.BytesIO(marker))
    raw = stream.getvalue()

    def blob(media, data):
        digest = sha(data)
        (folder / digest).write_bytes(data)
        return {
            "mediaType": DOCKER + media,
            "size": len(data),
            "digest": "sha256:" + digest,
        }

    config = json.dumps(
        {
            "architecture": "amd64",
            "os": "linux",
            "config": {},
            "rootfs": {"type": "layers", "diff_ids": ["sha256:" + sha(raw)]},
            "history": [{"created_by": "Fleet private rehearsal"}],
        }
    ).encode()
    manifest = {
        "schemaVersion": 2,
        "mediaType": DOCKER + "distribution.manifest.v2+json",
        "config": blob("container.image.v1+json", config),
        "layers": [blob("image.rootfs.diff.tar.gzip", gzip.compress(raw, mtime=0))],
    }
    data = json.dumps(manifest).encode()
    (folder / "manifest.json").write_bytes(data)
    return "sha256:" + sha(data)


def scoped_token(repo, token):
    """Inspect the grant from the fixed TLS issuer. The registry verifies its signature."""
    if repo not in (*PRODUCTION, SCRATCH):
        raise ValueError("Unexpected repository")
    credentials = base64.b64encode(f"dub19:{token}".encode()).decode()
    query = urlencode(
        {"service": "registry.docker.io", "scope": f"repository:dub19/{repo}:pull,push"}
    )
    conn = http.client.HTTPSConnection("auth.docker.io", timeout=25)
    try:
        conn.request(
            "GET", "/token?" + query, headers={"Authorization": "Basic " + credentials}
        )
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError("Registry exchange refused")
        grant = json.loads(response.read(64 * 1024))["token"]
    finally:
        conn.close()
    if not isinstance(grant, str) or not re.fullmatch(
        r"[\w-]+\.[\w-]+\.[\w-]+", grant, re.ASCII
    ):
        raise ValueError("Unrecognized registry grant")
    claims = json.loads(base64.urlsafe_b64decode(grant.split(".")[1] + "==="))
    access = claims["access"]
    now = int(time.time())
    if (
        claims["iss"] != "auth.docker.io"
        or claims["aud"] != "registry.docker.io"
        or not claims.get("sub")
        or not now + 30 < claims["exp"] <= now + 600
        or not now - 60 <= claims["iat"] <= now + 30
        or claims.get("nbf", 0) > now + 30
        or len(access) != 1
        or access[0]["type"] != "repository"
        or access[0]["name"] != "dub19/" + repo
        or sorted(access[0]["actions"]) != ["pull", "push"]
    ):
        raise ValueError("Unexpected registry grant")
    return grant


def exchange(conn, method, path, headers, body, expected):
    try:
        conn.request(method, path, headers=headers, body=body)
        response = conn.getresponse()
        if response.status not in expected:
            raise RuntimeError("Unexpected registry response")
        data = response.read(1024 * 1024 + 1)
        if len(data) > 1024 * 1024:
            raise ValueError("Unexpected response size")
        return response.status, response.getheader("Location"), data
    finally:
        conn.close()


def copy_check(root, ref, grant, *, loopback=False):
    """Only a random private tag or an isolated test registry. No login file."""
    if loopback:
        if ref != "127.0.0.1:5111/factory/identity:trial" or grant is not None:
            raise ValueError("Unexpected test destination")
        host, repo, tag = "127.0.0.1:5111", "factory/identity", "trial"
        scheme = "http"
    else:
        if (
            not re.fullmatch(r"dub19/aio-fleet-rehearsal:probe-[0-9a-f]{32}", ref)
            or not grant
        ):
            raise ValueError("Unexpected private destination")
        host = "registry-1.docker.io"
        repo, tag = ref.split(":")
        scheme = "https"
    prefix = "/v2/" + repo + "/"
    origin = scheme + "://" + host

    def request(method, path, expected, body=None, media=None):
        if not path.startswith(prefix):
            raise ValueError("Unexpected repository path")
        headers = {} if loopback else {"Authorization": "Bearer " + grant}
        if media:
            headers["Accept" if method == "GET" else "Content-Type"] = media
        client = http.client.HTTPConnection if loopback else http.client.HTTPSConnection
        return exchange(client(host, timeout=30), method, path, headers, body, expected)

    def download(path):
        status, location, data = request("GET", path, (200, 302, 307))
        if status == 200:
            return data
        # Blob redirects can use signed CDN URLs. Never forward the registry grant.
        target = urlsplit(location or "")
        if (
            loopback
            or target.scheme != "https"
            or not re.fullmatch(
                r"production\.cloudflare\.docker\.com|production\.cloudfront\.docker\.com|docker-images-prod\.[a-z0-9]+\.r2\.cloudflarestorage\.com",
                target.netloc,
            )
        ):
            raise ValueError("Unexpected download redirect")
        return exchange(
            http.client.HTTPSConnection(target.netloc, timeout=30),
            "GET",
            target.path + ("?" + target.query if target.query else ""),
            {},
            None,
            (200,),
        )[2]

    source = root / "source"
    digest = fixture(source, secrets.token_bytes(32))
    manifest = (source / "manifest.json").read_bytes()
    doc = json.loads(manifest)
    blobs = {}
    for item in [doc["config"], *doc["layers"]]:
        key = item["digest"]
        data = (source / key.removeprefix("sha256:")).read_bytes()
        blobs[key] = data
        start = prefix + "blobs/uploads/"
        _, location, _ = request("POST", start, (202,), b"")
        url = urlsplit(urljoin(origin + start, location or ""))
        if (
            not location
            or url.scheme != scheme
            or url.netloc != host
            or url.fragment
            or not re.fullmatch(re.escape(start) + r"[a-zA-Z0-9_-]+", url.path)
            or "digest" in parse_qs(url.query, keep_blank_values=True)
        ):
            raise ValueError("Unexpected upload location")
        target = (
            url.path + "?" + (url.query + "&" if url.query else "") + "digest=" + key
        )
        request("PUT", target, (201,), data, "application/octet-stream")
    path = prefix + "manifests/" + tag
    request("PUT", path, (201,), manifest, doc["mediaType"])
    raw = request("GET", path, (200,), media=doc["mediaType"])[2]
    if raw != manifest or any(
        download(prefix + "blobs/" + key) != data for key, data in blobs.items()
    ):
        raise ValueError("Round-trip bytes differ")
    return digest


def verified_owner(user, token):
    """Confirm the actual Hub identity, independent of the configured username."""
    if user != "dub19" or not token:
        raise ValueError("Expected the Fleet owner and a dedicated publishing token")
    bearer = hub("/v2/auth/token", login={"identifier": user, "secret": token})[
        "access_token"
    ]
    if (
        not isinstance(bearer, str)
        or not bearer
        or hub("/v2/user/", bearer=bearer)["username"] != user
    ):
        raise ValueError("Unexpected Hub identity")
    return bearer


def probe(mode, user, token):
    if mode not in ("private", "grants"):
        raise ValueError("Unexpected probe")
    bearer = verified_owner(user, token)
    if mode == "grants":
        for repo in PRODUCTION:
            require_repo(user, repo, bearer, private=False)
            scoped_token(repo, token)
        print("Four separate repository grants checked. No public writes.")
        return
    with tempfile.TemporaryDirectory() as directory:
        require_repo(user, SCRATCH, bearer, private=True)
        grant = scoped_token(SCRATCH, token)
        ref = user + "/" + SCRATCH + ":probe-" + secrets.token_hex(16)
        require_repo(user, SCRATCH, bearer, private=True)
        digest = copy_check(Path(directory), ref, grant)
        require_repo(user, SCRATCH, bearer, private=True)
        print("Private manifest, config and layer verified", digest)


def main():
    if (
        os.getenv("GITHUB_EVENT_NAME") != "workflow_dispatch"
        or os.getenv("GITHUB_WORKFLOW_REF") != WORKFLOW
        or os.getenv("GITHUB_RUN_ATTEMPT") != "1"
        or os.getenv("GITHUB_REF_PROTECTED") != "true"
        or os.getenv("GITHUB_ACTOR") != "wgross19"
        or os.getenv("GITHUB_TRIGGERING_ACTOR") != "wgross19"
        or os.getenv("RUNNER_ENVIRONMENT") != "github-hosted"
        or os.getenv("GITHUB_REF") != "refs/heads/main"
    ):
        raise SystemExit("Protected main workflow required")
    try:
        probe(
            os.environ["PROBE_MODE"],
            os.environ.pop("PUBLISHER_ID"),
            os.environ.pop("PUBLISHER_TOKEN"),
        )
    except (
        ValueError,
        KeyError,
        TypeError,
        RuntimeError,
        OSError,
        http.client.HTTPException,
        AttributeError,
        IndexError,
    ):
        raise SystemExit(
            "Check identity, private repository visibility, permissions and registry access."
        ) from None


if __name__ == "__main__":
    main()
