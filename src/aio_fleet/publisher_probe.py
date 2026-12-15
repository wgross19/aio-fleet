"""Manual protected identity check. No app checkout, build or public write."""

import gzip
import hashlib
import http.client
import io
import json
import os
import re
import secrets
import subprocess
import tarfile
import tempfile
from pathlib import Path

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
        or (not private and permissions["admin"] is not False)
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


def copy_check(root, ref, auth, *, loopback=False):
    if loopback:
        if ref != "127.0.0.1:5111/factory/identity:trial":
            raise ValueError("Unexpected test destination")
    elif not re.fullmatch(
        r"[a-z0-9]{4,30}/aio-fleet-rehearsal:probe-[0-9a-f]{32}", ref
    ) or ref.startswith("dub19/"):
        raise ValueError("Unexpected private destination")
    source = root / "source"
    dest = root / "download"
    digest = fixture(source, secrets.token_bytes(32))
    remote = "docker://" + ("" if loopback else "docker.io/") + ref
    env = {"PATH": "/usr/bin:/bin", "HOME": str(root)}
    for direction, src, dst in (
        ("dest", "dir:" + str(source), remote),
        ("src", remote, "dir:" + str(dest)),
    ):
        cmd = ["/usr/bin/skopeo", "copy", "--preserve-digests", "--authfile", str(auth)]
        if loopback:
            cmd.append("--" + direction + "-tls-verify=false")
        subprocess.run(
            [*cmd, src, dst],
            check=True,
            timeout=90,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
        )
    for path in source.iterdir():
        if path.read_bytes() != (dest / path.name).read_bytes():
            raise ValueError("Round-trip bytes differ")
    return digest


def probe(mode, user, token):
    if (
        mode not in ("private", "grants")
        or not re.fullmatch("[a-z0-9]{4,30}", user)
        or user == "dub19"
        or not token
    ):
        raise ValueError("Dedicated credentials required")
    bearer = hub("/v2/auth/token", login={"identifier": user, "secret": token})[
        "access_token"
    ]
    if not isinstance(bearer, str) or not bearer:
        raise ValueError("Missing session")
    if mode == "grants":
        for repo in PRODUCTION:
            require_repo("dub19", repo, bearer, private=False)
        print("Four public repository grants verified. No registry writes.")
        return
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        auth = root / "auth.json"
        require_repo(user, SCRATCH, bearer, private=True)
        subprocess.run(
            [
                "/usr/bin/skopeo",
                "login",
                "--authfile",
                str(auth),
                "--username",
                user,
                "--password-stdin",
                "docker.io",
            ],
            input=token.encode(),
            check=True,
            timeout=45,
            env={"PATH": "/usr/bin:/bin", "HOME": directory},
            capture_output=True,
        )
        ref = user + "/" + SCRATCH + ":probe-" + secrets.token_hex(16)
        require_repo(user, SCRATCH, bearer, private=True)
        digest = copy_check(root, ref, auth)
        require_repo(user, SCRATCH, bearer, private=True)
        print("Private manifest, config and layer verified", digest)


def main():
    if (
        os.getenv("GITHUB_EVENT_NAME") != "workflow_dispatch"
        or os.getenv("GITHUB_WORKFLOW_REF") != WORKFLOW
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
        subprocess.SubprocessError,
    ):
        raise SystemExit(
            "Check identity, private repository visibility, permissions and registry access."
        ) from None


if __name__ == "__main__":
    main()
