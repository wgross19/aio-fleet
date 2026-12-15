"""Disposable recovery of packaged apps. No user paths, credentials or live endpoints."""

import json
import os
import platform
import re
import secrets
import subprocess
import time
import uuid
from contextlib import ExitStack
from urllib.parse import urlencode

GBRAIN = "gbrain-aio"
HONCHO = "honcho-aio"
MOUNTS = {
    GBRAIN: ("/data/aio", "/source/brain"),
    HONCHO: ("/data/postgres", "/data/redis", "/var/lib/honcho"),
}
ORIGIN = "https://127.0.0.1:3132"
CERT = "/data/aio/caddy/certs/cert.pem"
SLUG = "notes/flight-log"


def require(ok, detail):
    if not ok:
        raise RuntimeError(detail)


def docker(*args, stdin=None, timeout=180):
    result = subprocess.run(
        ["docker", *args],
        input=stdin or "",
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if result.returncode:
        # Avoid dumping arguments, upstream exceptions or arbitrary application logs.
        hints = set(
            re.findall(
                r"recovery_required|permission denied|authentication failed|linked or special file|files changed|no such file|already exists|connection refused|could not resolve|certificate problem|missing or linked|not found|no persistent|unrecognized option|invalid scope|invalid grant",
                (result.stderr + result.stdout).lower(),
            )
        )
        raise RuntimeError(
            f"Docker {args[0]} exited {result.returncode} {sorted(hints)}"
        )
    return result.stdout.strip()


def request(name, url, body=None, *, token=None, form=False):
    args = [
        "curl",
        "-sS",
        "--max-time",
        "40",
        "--max-filesize",
        "2097152",
        "-w",
        r"\n%{http_code}",
    ]
    if url.startswith(ORIGIN + "/"):
        args += ["--cacert", CERT, "-H", "Accept: application/json, text/event-stream"]
    if token:
        args += ["-H", "Authorization: Bearer " + token]
    if body is not None:
        args += [
            "-H",
            "Content-Type: "
            + ("application/x-www-form-urlencoded" if form else "application/json"),
            "--data-binary",
            "@-",
        ]
    raw = docker(
        "exec",
        "-i",
        name,
        *args,
        url,
        stdin=(urlencode(body) if form else json.dumps(body))
        if body is not None
        else "",
    )
    data, _, status = raw.rpartition("\n")
    return int(status), data


def wait_ready(name, app):
    url = ORIGIN + "/health" if app == GBRAIN else "http://127.0.0.1:8000/health"
    for _ in range(100):
        if docker("inspect", "-f", "{{.State.Running}}", name) != "true":
            break
        try:
            if request(name, url)[0] == 200:
                return
        except RuntimeError:
            pass
        time.sleep(2)
    diagnostics(name)
    raise RuntimeError("Application did not become healthy")


def diagnostics(name):
    log = subprocess.run(
        ["docker", "logs", "--tail", "500", name],
        check=False,
        capture_output=True,
        timeout=15,
    )
    markers = re.findall(
        r"exec format error|permission denied|authentication failed|invalid configuration|missing|failed|error|timeout|traceback|connection refused|unreachable|dimension verified|probe skipped|no such file|temporary failure|tiktoken|certificate|invalid request|migration|alembic|database is ready|panic|unsupported|pg_verifybackup|mismatch",
        (log.stdout + log.stderr).decode(errors="ignore").lower(),
    )
    print(
        "Service markers",
        {k: markers.count(k) for k in sorted(set(markers))},
        flush=True,
    )


def volumes(stack, paths):
    result = {}
    for path in paths:
        volume = docker("volume", "create")
        require(re.fullmatch("[a-f0-9]{64}", volume), "Expected random Docker volume")
        stack.callback(docker, "volume", "rm", volume)
        result[path] = volume
    return result


def mounts(paths):
    return [x for path, volume in paths.items() for x in ("-v", volume + ":" + path)]


def copy_restore(image, app, point, recovery, target):
    require(re.fullmatch("[0-9]{8}T[0-9]{6}Z-manual", point), "Bad recovery point")
    require(
        set(target) == set(MOUNTS[app])
        and len(set(target.values())) == len(target)
        and recovery not in target.values(),
        "Invalid recovery mounts",
    )
    # The data helper has only the read-only staged restore and empty, new volumes.
    script = """
        for dir do test -z "$(ls -A "$dir")" || exit 1; done
        cd "/input/$POINT"
    """
    if app == GBRAIN:
        script += """
        mkdir -p /data/aio/data
        cp -a postgres /data/aio/data/postgres
        cp -a state /data/aio/gbrain-home
        cp -a caddy /data/aio/caddy
        cp -a brain/. /source/brain/
        """
    else:
        script += """
        cp -a postgres/. /data/postgres/
        cp -a redis/. /data/redis/
        cp -a state/. /var/lib/honcho/
        """
    docker(
        "run",
        "--rm",
        "--network",
        "none",
        "--entrypoint",
        "sh",
        "-e",
        "POINT=" + point,
        "-v",
        recovery + ":/input:ro",
        *mounts(target),
        image,
        "-ec",
        script,
        "copy",
        *target,
    )


def gcli(name, *args, stdin=None):
    return docker("exec", "-i", name, "gosu", "gbrain", "gbrain", *args, stdin=stdin)


def write_page(name, marker):
    print("Writing controlled page", flush=True)
    gcli(
        name,
        "put",
        SLUG,
        "--source-id",
        "brain",
        "--request-id",
        str(uuid.uuid4()),
        "--content-origin",
        "tool_output",
        stdin=f"---\ntitle: Flight log\ntype: note\n---\n\n# Flight log\n\n{marker}\n",
    )
    require(
        marker in docker("exec", name, "cat", f"/source/brain/{SLUG}.md"),
        "Page missing on disk",
    )


def rpc_result(raw, ident):
    events = [line[5:].strip() for line in raw.splitlines() if line.startswith("data:")]
    matches = [
        v for text in events or [raw] if (v := json.loads(text)).get("id") == ident
    ]
    require(len(matches) == 1, "Missing or ambiguous MCP response")
    doc = matches[0]
    require(
        doc.get("jsonrpc") == "2.0"
        and type(doc["id"]) is int
        and "error" not in doc
        and isinstance(doc.get("result"), dict),
        "MCP request failed",
    )
    return doc["result"]


def read_page(name, identity, marker, absent):
    print("Checking OAuth, TLS and MCP page", flush=True)
    client, secret, cert = identity
    require(
        docker("exec", name, "sha256sum", CERT).split()[0] == cert,
        "TLS certificate changed",
    )
    init = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "fleet", "version": "1"},
        },
    }
    require(
        request(name, ORIGIN + "/mcp", init)[0] in (401, 403), "MCP unexpectedly open"
    )
    status, raw = request(
        name,
        ORIGIN + "/token",
        {
            "grant_type": "client_credentials",
            "client_id": client,
            "client_secret": secret,
            "scope": "read",
        },
        form=True,
    )
    require(status == 200, f"OAuth HTTP {status}")
    token = json.loads(raw)["access_token"]
    require(bool(token), "Empty access token")
    status, raw = request(name, ORIGIN + "/mcp", init, token=token)
    require(
        status == 200 and "tools" in rpc_result(raw, 1)["capabilities"],
        "MCP initialization failed",
    )
    status, _ = request(
        name,
        ORIGIN + "/mcp",
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        token=token,
    )
    require(status in (200, 202, 204), "Initialization notification failed")
    call = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {
            "name": "get_page",
            "arguments": {"slug": SLUG, "source_id": "brain", "include_content": True},
        },
    }
    status, raw = request(name, ORIGIN + "/mcp", call, token=token)
    require(status == 200, f"Read HTTP {status}")
    result = rpc_result(raw, 2)
    require(result.get("isError", False) is False, "MCP tool returned an error")
    content = "".join(
        item["text"] for item in result["content"] if item["type"] == "text"
    )
    disk = docker("exec", name, "cat", f"/source/brain/{SLUG}.md")
    for value in (content, disk):
        require(marker in value and absent not in value, "Unexpected page version")


class Brain:
    app = GBRAIN
    network = "none"
    extra = ()

    def __init__(self):
        self.env = {
            "AIO_APPDATA": "/data/aio",
            "GBRAIN_LAN_BIND": "127.0.0.1",
            "GBRAIN_PUBLIC_URL": ORIGIN,
            "POSTGRES_USER": "gbrain",
            "POSTGRES_DB": "gbrain",
            "GBRAIN_ADMIN_BOOTSTRAP_TOKEN": secrets.token_hex(24),
        }

    def seed(self, name):
        # Prepare a writable disposable source only on the original fixture.
        docker("exec", name, "chown", "99:100", "/source")
        docker("exec", name, "bash", "/usr/local/bin/gbrain-first-boot", timeout=420)
        write_page(name, "amberwindow137")
        # Preserve the original writer reservation. Never synthesize one on restore.
        docker(
            "exec",
            name,
            "gosu",
            "gbrain",
            "sh",
            "-ec",
            """
            set -- /source/.gbrain-owner-*.json
            test "$#" = 1 && test -s "$1" && test ! -L "$1" || exit 1
            dest=/data/aio/gbrain-home/.gbrain/persistence/source-parent-reservation.json
            test ! -L "$dest"
            if test ! -e "$dest"; then install -m 600 "$1" "$dest"; fi
            cmp -s "$1" "$dest"
        """,
        )
        print("Registering disposable read client", flush=True)
        out = gcli(
            name,
            "auth",
            "register-client",
            "flight-reader",
            "--source",
            "brain",
            "--scopes",
            "read",
            "--token-endpoint-auth-method",
            "client_secret_post",
        )
        self.identity = tuple(
            re.search(r"Client " + field + r":\s+(\S+)", out)[1]
            for field in ("ID", "Secret")
        ) + (docker("exec", name, "sha256sum", CERT).split()[0],)
        self.check(name)

    def check(self, name, edited=False):
        markers = ["amberwindow137", "cedarvoyage924"]
        read_page(name, self.identity, markers[edited], markers[not edited])

    def edit(self, name):
        write_page(name, "cedarvoyage924")
        self.check(name, True)


def exercise(case, image, stack):
    app = case.app
    original = volumes(stack, MOUNTS[app])
    target = volumes(stack, MOUNTS[app])
    staging = volumes(stack, ("/backups", "/restore"))
    require(
        set(original.values()).isdisjoint(target.values()),
        "Restore cannot share original storage",
    )
    env = {**case.env, "POSTGRES_PASSWORD": secrets.token_hex(24)}
    flags = [v for key, value in env.items() for v in ("-e", key + "=" + value)]

    def boot(paths):
        name = "restore-" + secrets.token_hex(12)
        docker(
            "run",
            "-d",
            "--network",
            case.network,
            "--name",
            name,
            "--memory",
            "3g",
            "--memory-swap",
            "3g",
            "--cpus",
            "2",
            *flags,
            *mounts(paths),
            *case.extra,
            image,
        )
        stack.callback(docker, "rm", "-fv", name)
        wait_ready(name, app)
        return name

    source = boot({**original, **staging})
    case.seed(source)
    print("Creating and verifying populated backup", flush=True)
    point = docker("exec", source, "aio", "backup", "create", timeout=600)
    require(re.fullmatch("[0-9]{8}T[0-9]{6}Z-manual", point), "Bad point")
    for op in ("verify", "restore"):
        docker("exec", source, "aio", "backup", op, point, timeout=600)
    copy_restore(image, app, point, staging["/restore"], target)
    print("Starting restored application on independent volumes", flush=True)
    restored = boot(target)
    case.check(restored)
    docker("restart", restored)
    wait_ready(restored, app)
    case.check(restored)
    case.edit(restored)
    docker("restart", restored)
    wait_ready(restored, app)
    case.check(restored, True)
    case.check(source)
    for role, name in (("original", source), ("restored", restored)):
        print(
            role,
            "peak memory bytes",
            docker("exec", name, "cat", "/sys/fs/cgroup/memory.peak"),
            flush=True,
        )
    print(
        "Verified independent populated restore, restart and new write", app, flush=True
    )


def main():
    require(
        os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
        and not os.getenv("DOCKER_HOST"),
        "Disposable hosted runner required",
    )
    arch = {"x86_64": "amd64", "aarch64": "arm64"}[platform.machine()]
    image = docker("image", "inspect", "-f", "{{.Id}}", "restore:local")
    require(
        docker("image", "inspect", "-f", "{{.Architecture}}", image) == arch,
        "Native image required",
    )
    print("Candidate", arch, image, flush=True)
    with ExitStack() as stack:
        require(os.environ["APP"] == GBRAIN, "Unknown rehearsal")
        exercise(Brain(), image, stack)


if __name__ == "__main__":
    main()
