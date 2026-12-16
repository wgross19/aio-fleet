"""Disposable recovery of packaged apps. No user paths, credentials or live endpoints."""

import hashlib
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
CHART = b"station,time\nalpha,1400\nbravo,1700\n"


def require(ok, detail):
    if not ok:
        raise RuntimeError(detail)


class WriterStatusChanged(RuntimeError):
    """The read-only inspection overlapped a change in writer state."""


def docker(*args, stdin=None, timeout=180):
    try:
        result = subprocess.run(
            ["docker", *args],
            input=stdin or "",
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"Docker {args[0]} timed out") from None
    if result.returncode:
        # Avoid dumping arguments, upstream exceptions or arbitrary application logs.
        hints = set(
            re.findall(
                r"recovery_required|permission denied|authentication failed|linked or special file|files changed|no such file|already exists|connection refused|could not resolve|certificate problem|physical_root_directory_changed|writer_[a-z_]+|ownership_reservation_missing|owner_marker_missing|missing or linked|not found|no persistent|unrecognized option|invalid scope|invalid grant|[a-z]+error:|config.json exists|first boot|registering source|federating existing source|error:|already registered|owned by|reserved|conflict|already bound|fatal:|git init|unsafe|no database|not a git|not writable|failed|existing|unknown|not allowed|database|refused|not configured|locked|command not found|requires|invalid|not empty|permission|timeout",
                (result.stderr + result.stdout).lower(),
            )
        )
        if (
            result.returncode == 1
            and args[0] == "exec"
            and args[3:9] == ("gosu", "gbrain", "gbrain", "sources", "writer", "status")
            and args[-1] == "--json"
            and hints == {"writer_admin_state_changed"}
        ):
            raise WriterStatusChanged("Writer changed during read-only status check")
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
        for dir do test -z "$(ls -A "$dir")" || { echo 'Target not empty' >&2; exit 1; }; done
        cd "/input/$POINT"
    """
    if app == GBRAIN:
        script += """
        mkdir -p /data/aio/data
        cp -a postgres /data/aio/data/postgres
        cp -a state /data/aio/gbrain-home
        cp -a caddy /data/aio/caddy
        cp -a brain/. /source/brain/
        # aio's verified staging copy is owned by the recovery process. This
        # synthetic library had exactly one uid/gid. Reapply it only to the
        # new, separate fixture volume, including the private writer stamp.
        chown -R 99:100 /source/brain
        test "$(stat -c '%u:%g:%a' /source/brain/.gbrain-owner.json)" = '99:100:600'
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
        # Docker populates empty volumes with image files (including skeleton
        # files in Honcho's home) unless copying is disabled on the first mount.
        *(
            value
            for path, volume in target.items()
            for value in (
                "--mount",
                f"type=volume,src={volume},dst={path},volume-nocopy",
            )
        ),
        image,
        "-ec",
        script,
        "copy",
        *target,
    )


def gcli(name, *args, stdin=None):
    return docker("exec", "-i", name, "gosu", "gbrain", "gbrain", *args, stdin=stdin)


def write_page(name, marker, revision=None):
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
        *(("--expected-revision", revision) if revision else ()),
        stdin=f"---\ntitle: Flight log\ntype: note\n---\n\n# Flight log\n\n[Chart](chart.csv)\n\n{marker}\n",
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
    disk = docker("exec", name, "cat", f"/source/brain/{SLUG}.md")
    return page_revision(result, disk, marker, absent)


def page_revision(result, disk, marker, absent):
    page = json.loads(result["content"][0]["text"])
    for value in (page["content"], disk):
        require(marker in value and absent not in value, "Unexpected page version")
    revision = page["revision"]
    require(isinstance(revision, str) and bool(revision.strip()), "Missing revision")
    return revision


def writer_state(doc):
    (binding,) = doc["bindings"]
    require(
        binding["source_id"] == "brain"
        and binding["local_path"] == "/source/brain"
        and doc["local_host_id"]
        and doc["local_host_id"] == binding["owner_host_id"]
        and not doc["admin_lock"]["locked"]
        and re.fullmatch("[a-f0-9]{64}", doc["admin_state"]),
        "Unexpected writer or source",
    )
    return binding, doc["admin_state"]


def relocate_fixture(name):
    # A copied root is a different directory. This is a deliberate host-admin
    # operation on the isolated, generated fixture only. Never run at app boot.
    def writer(*args):
        return json.loads(gcli(name, "sources", "writer", *args, "--json"))

    print("Inspecting copied writer and reservation", flush=True)
    info = writer("status", "brain")
    old, before = writer_state(info)
    require(
        old["state"] == "active"
        and info["onboarding"]["sources"][0]["state"] == "recovery_required",
        "Expected a fenced copy",
    )
    records = """
        set -- /source/.gbrain-owner-*.json
        dest=/data/aio/gbrain-home/.gbrain/persistence/source-parent-reservation.json
        test "$#" = 1 && test -s "$1" && test ! -L "$1" && test -s "$dest" && test ! -L "$dest" || exit 1
    """
    docker(
        "exec",
        name,
        "sh",
        "-ec",
        records + 'cmp -s "$1" "$dest" && chown 99:100 /source',
    )
    flags = ("brain", "--self-transfer", "--confirm-relocated-root")
    preview = writer("transfer", "prepare", *flags, "--dry-run")
    require(preview.get("relocated") is True, "Relocated root was not verified")
    print("Preparing fixture transfer", flush=True)
    plan = writer(
        "transfer",
        "prepare",
        *flags,
        "--admin-intent",
        "writer_transfer_prepare",
        "--expected-state",
        before,
    )
    current, after = writer_state(writer("status", "brain"))
    digest = plan["manifest"]["digest"]
    epoch = str(plan["owner_epoch"])
    require(
        plan["prepared"] is True
        and plan["source_id"] == "brain"
        and old["worktree_id"] == plan["worktree_id"] == current["worktree_id"]
        and epoch == current["owner_epoch"]
        and re.fullmatch("[0-9]+", epoch)
        and preview["manifest"]["digest"] == digest == current["manifest_digest"]
        and re.fullmatch("[a-f0-9]{64}", digest),
        "Unexpected transfer manifest",
    )
    accept = (
        "transfer",
        "accept",
        *flags,
        "--path",
        "/source/brain",
        "--expected-epoch",
        epoch,
        "--manifest",
        digest,
    )
    print("Verifying transfer against prepared manifest", flush=True)
    require(
        writer(*accept, "--dry-run")["manifest_matches"] is True,
        "Transfer preview mismatch",
    )
    result = writer(
        *accept, "--admin-intent", "writer_transfer_accept", "--expected-state", after
    )
    active, _ = writer_state(writer("status", "brain"))
    require(
        result["transferred"] is True
        and active["state"] == "active"
        and active["worktree_id"] == old["worktree_id"],
        "Writer transfer failed",
    )
    # The wrapper restores the saved parent reservation on every restart.
    # Save the newly issued record only after the checked self-transfer.
    docker(
        "exec",
        name,
        "gosu",
        "gbrain",
        "sh",
        "-ec",
        records + 'install -m 600 "$1" "$dest" && cmp -s "$1" "$dest"',
    )
    print("Verified relocated fixture writer transfer", flush=True)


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
        require(
            docker("exec", name, "sha256sum", "/source/brain/notes/chart.csv").split()[
                0
            ]
            == hashlib.sha256(CHART).hexdigest(),
            "Chart bytes changed",
        )
        markers = ["amberwindow137", "cedarvoyage924"]
        revision = read_page(name, self.identity, markers[edited], markers[not edited])
        if not hasattr(self, "baseline"):
            self.baseline = revision
        require((revision != self.baseline) == edited, "Unexpected page revision")
        return revision

    def edit(self, name):
        relocate_fixture(name)
        write_page(name, "cedarvoyage924", self.baseline)
        self.check(name, True)


class Memory:
    app = HONCHO
    api = "http://127.0.0.1:8000/v3/workspaces"
    messages = api + "/flight/sessions/record/messages"
    colors = ("indigo813", "saffron419")

    def __init__(self, image, stack):
        import threading
        from http.server import ThreadingHTTPServer

        from fixture_provider import Provider

        # Obtain the two tokenizer tables before isolating the service. The
        # pinned app's tokenizer verifies the model data in this empty cache.
        cache = volumes(stack, ("/tables",))["/tables"]
        print("Priming tokenizer tables outside the workload", flush=True)
        docker(
            "run",
            "--rm",
            "--entrypoint",
            "/opt/honcho/.venv/bin/python",
            "-e",
            "TIKTOKEN_CACHE_DIR=/tables",
            "-v",
            cache + ":/tables",
            image,
            "-c",
            "import tiktoken; tiktoken.get_encoding('cl100k_base'); tiktoken.get_encoding('o200k_base')",
        )
        self.extra = ["-v", cache + ":/tables:ro"]
        self.network = "fixture-" + secrets.token_hex(10)
        docker("network", "create", "--internal", self.network)
        stack.callback(docker, "network", "rm", self.network)
        gateway = docker(
            "network",
            "inspect",
            "-f",
            "{{(index .IPAM.Config 0).Gateway}}",
            self.network,
        )
        server = stack.enter_context(ThreadingHTTPServer((gateway, 0), Provider))
        server.key = secrets.token_hex(20)
        server.counts = {"/v1/embeddings": 0, "/v1/chat/completions": 0}
        server.rejected = 0
        self.server = server
        threading.Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.shutdown)
        self.env = {
            "CHAT_MODEL": "local/fixture-chat",
            "EMBEDDING_MODEL": "local/fixture-embedding",
            "LOCAL_BASE_URL": f"http://{gateway}:{server.server_port}/v1",
            "LOCAL_API_KEY": server.key,
            "EMBEDDING_VECTOR_DIMENSIONS": "768",
            "AUTH_USE_AUTH": "true",
            "TIKTOKEN_CACHE_DIR": "/tables",
            "DERIVER_REPRESENTATION_BATCH_WORK_UNIT_TARGET_TOKENS": "0",
            "DERIVER_POLLING_STARTUP_JITTER_SECONDS": "0",
            "DERIVER_POLLING_BACKOFF_ENABLED": "false",
        }
        self.keys = []

    def authenticated(self, name, url, body=None):
        status, data = request(name, url, body, token=self.token)
        require(status in (200, 201), f"Authenticated Honcho request returned {status}")
        return json.loads(data)

    def seed(self, name):
        print("Creating authenticated workspace and session", flush=True)
        self.token = docker(
            "exec",
            name,
            "bash",
            "-ec",
            """
            . /usr/local/lib/honcho-aio-lib.sh
            load_runtime
            cd /opt/honcho
            gosu honcho /opt/honcho/.venv/bin/python -c 'from src.security import create_admin_jwt; print(create_admin_jwt())'
        """,
        ).splitlines()[-1]
        require(self.token.count(".") == 2, "Missing temporary application token")
        for path, item in (
            ("", "flight"),
            ("/flight/peers", "pilot"),
            ("/flight/sessions", "record"),
        ):
            self.authenticated(name, self.api + path, {"id": item})
        require(
            docker("exec", name, "redis-cli", "SET", "flight:proof", "retained")
            == "OK",
            "Redis seed failed",
        )
        self.write(name, 0)
        self.check(name)

    def stored(self, name, which):
        # Only internal test markers can enter these fixed, read-only queries.
        color = self.colors[which]
        sql = f"""SELECT
          EXISTS(SELECT 1 FROM message_embeddings WHERE workspace_name='flight'
            AND content LIKE '%{color}%' AND vector_dims(embedding)=768),
          EXISTS(SELECT 1 FROM documents WHERE workspace_name='flight'
            AND content LIKE '%{color}%' AND vector_dims(embedding)=768 AND deleted_at IS NULL),
          EXISTS(SELECT 1 FROM queue WHERE workspace_name='flight' AND error IS NOT NULL)"""
        return docker(
            "exec",
            name,
            "gosu",
            "postgres",
            "psql",
            "-d",
            "honcho",
            "-AtqX",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            sql,
        )

    def upload(self, name):
        key = self.keys[0][0]
        require(re.fullmatch("[a-zA-Z0-9_-]+", key), "Unexpected message ID")
        sql = f"""SELECT internal_metadata->>'file_id' FROM messages WHERE workspace_name='flight'
            AND public_id='{key}' AND internal_metadata->>'filename'='cabin.txt'
            AND internal_metadata->>'content_type'='text/plain'
            AND internal_metadata->>'total_chunks'='1' AND internal_metadata->>'chunk_index'='0'"""
        return docker(
            "exec",
            name,
            "gosu",
            "postgres",
            "psql",
            "-d",
            "honcho",
            "-AtqX",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            sql,
        )

    def write(self, name, which):
        previous = self.server.counts.copy()
        text = "I prefer " + self.colors[which] + " for the cabin."
        if which:
            result = self.authenticated(
                name,
                self.messages,
                {"messages": [{"peer_id": "pilot", "content": text}]},
            )
        else:
            # The upload API stores the extracted text and file metadata.
            raw = docker(
                "exec",
                "-i",
                name,
                "curl",
                "-fsS",
                "--max-time",
                "40",
                "-H",
                "Authorization: Bearer " + self.token,
                "-F",
                "peer_id=pilot",
                "-F",
                "file=@-;filename=cabin.txt;type=text/plain",
                self.messages + "/upload",
                stdin=text,
            )
            result = json.loads(raw)
        rows = result if isinstance(result, list) else result["messages"]
        require(
            len(rows) == 1 and re.fullmatch("[a-zA-Z0-9_-]+", rows[0]["id"]),
            "Expected stored message",
        )
        self.keys.append((rows[0]["id"], text))
        if not which:
            self.file_id = self.upload(name)
            require(
                re.fullmatch("[a-zA-Z0-9_-]+", self.file_id), "Missing upload identity"
            )
        print("Waiting for message embedding and derived observation", flush=True)
        for _ in range(45):
            evidence = self.stored(name, which)
            if evidence == "t|t|f" and all(
                v > previous[k] for k, v in self.server.counts.items()
            ):
                print(
                    "Verified authenticated message and derived 768d vectors",
                    which,
                    self.server.counts,
                    flush=True,
                )
                return
            time.sleep(2)
        print(
            "Vector flags and queue error",
            evidence,
            self.server.counts,
            "rejected",
            self.server.rejected,
            flush=True,
        )
        diagnostics(name)
        raise RuntimeError("Background work not verified")

    def check(self, name, edited=False):
        for token in (None, "invalid-fixture-token"):
            status = request(name, self.messages + "/" + self.keys[0][0], token=token)[
                0
            ]
            require(
                status in (401, 403), f"Expected a protected message, got HTTP {status}"
            )
        require(self.server.rejected == 0, "Unexpected model requests")
        for i, (key, text) in enumerate(self.keys):
            if i and not edited:
                require(
                    request(name, self.messages + "/" + key, token=self.token)[0]
                    == 404,
                    "Restored write affected original",
                )
                continue
            msg = self.authenticated(name, self.messages + "/" + key)
            require(
                msg["content"] == text and msg["id"] == key, "Message was not preserved"
            )
            require(self.stored(name, i) == "t|t|f", "Restored vector or worker error")
        require(self.upload(name) == self.file_id, "Uploaded file metadata changed")
        require(
            docker("exec", name, "redis-cli", "GET", "flight:proof") == "retained",
            "Redis restore failed",
        )
        print(
            "Verified original token, session, Redis and derived documents", flush=True
        )

    def edit(self, name):
        self.write(name, 1)
        self.check(name, True)


def measure(name, app, phase):
    data = docker("exec", name, "du", "-sk", *MOUNTS[app])
    cpu = docker("exec", name, "cat", "/sys/fs/cgroup/cpu.stat")
    record = {
        "data_bytes": 1024 * sum(int(line.split()[0]) for line in data.splitlines()),
        "peak_memory_bytes": int(
            docker("exec", name, "cat", "/sys/fs/cgroup/memory.peak")
        ),
        "cpu_usec": int(re.search(r"usage_usec (\d+)", cpu)[1]),
    }
    require(min(record.values()) > 0, "Missing workload measurements")
    print("Workload", phase, json.dumps(record), flush=True)


def interrupted_transaction(name, app):
    """Interrupt synthetic, transactional DDL on just the restored instance."""
    require(
        re.fullmatch(r"restore-[0-9a-f]{24}", name), "Expected owned trial container"
    )
    db = "gbrain" if app == GBRAIN else "honcho"
    client = (
        "gosu",
        "postgres",
        "psql",
        "-XAtq",
        "-v",
        "ON_ERROR_STOP=1",
        "-d",
        db,
        "-c",
    )

    def query(sql):
        return docker("exec", name, *client, sql)

    absent = "SELECT to_regclass('public.fleet_interruption_probe') IS NULL"
    require(query(absent) == "t", "Probe relation already exists")
    docker(
        "exec",
        "-d",
        "-e",
        "PGAPPNAME=fleet-transaction",
        name,
        *client,
        "BEGIN; CREATE TABLE public.fleet_interruption_probe(id int); "
        "INSERT INTO public.fleet_interruption_probe VALUES(1); SELECT pg_sleep(90); ROLLBACK",
    )
    for _ in range(20):
        if (
            query(
                "SELECT count(*) FROM pg_stat_activity WHERE application_name='fleet-transaction' AND state='active' AND wait_event='PgSleep' AND xact_start IS NOT NULL"
            )
            == "1"
        ):
            break
        time.sleep(0.5)
    else:
        raise RuntimeError("No active DDL transaction observed")
    docker("kill", "--signal=KILL", name)
    require(
        docker("inspect", "-f", "{{.State.ExitCode}}", name) == "137",
        "Expected abrupt exit",
    )
    docker("start", name)
    wait_ready(name, app)
    require(query(absent) == "t", "Interrupted DDL survived crash")
    print("Verified rollback of interrupted synthetic DDL", flush=True)


# HTTP readiness precedes graph extraction and the doctor's atomic file
# replacements. This fresh, tracked, offline fixture has no Ollama endpoint.
# Its sync marker intentionally remains pending until a provider is configured.
FIRST_BOOT_RECEIPT = """
if test ! -e "$1/gbrain_index.py" && test ! -e "$1/gbrain_setup.py"; then
    echo legacy
    exit 0
fi
test -f "$1/gbrain_index.py" && test -f "$1/gbrain_setup.py" || exit 1
cd "$2"
if test -s aio-status.json && test -f graph-backfill.done && test -f first-doctor.done &&
   test -s last-doctor.json && test ! -e last-doctor.json.tmp &&
   test ! -e need-graph-backfill && test ! -e need-first-doctor; then
    cat aio-status.json
fi
"""


def wait_for_snapshot_source(name):
    """Quiesce only the restore fixture before seeding a new page."""
    for _ in range(100):
        raw = docker(
            "exec",
            name,
            "sh",
            "-ec",
            FIRST_BOOT_RECEIPT,
            "_",
            "/usr/local/lib",
            "/data/aio/gbrain-home/.gbrain",
        )
        if raw == "legacy":
            # Only the pinned historical wrapper predates the new receipts.
            script = "/usr/local/bin/gbrain-first-sync-post"
            require(
                docker("exec", name, "sha256sum", script)
                == "51b39cefc7806fce3d3b10195553fc264b63e2babc491f8b6a7f3c988fdbca19  "
                + script,
                "Unrecognized GBrain wrapper without first-index receipts",
            )
            return
        if raw:
            report = json.loads(raw)
            require(
                report.get("state") == "waiting_for_ollama"
                and report.get("source") == "brain",
                "Unexpected GBrain restore fixture state or source",
            )
            print("Verified first sync, graph and doctor before backup", flush=True)
            return
        time.sleep(2)
    raise RuntimeError("GBrain first sync, graph and doctor did not settle")


# Probe the same three trees and socket policy as the packaged backup helper.
# Keep all file names and their contents inside the disposable container.
STORAGE_SAMPLE = """
import hashlib, json, runpy, sys
from pathlib import Path
inventory = runpy.run_path(sys.argv[1])["inventory"]
result = {}
for label, path in zip(("home", "caddy", "brain"), sys.argv[2:], strict=True):
    root = Path(path)
    try:
        files = inventory(root, live_service=label != "brain")
    except FileNotFoundError:
        # A child disappeared between directory listing and hashing. This
        # preliminary read produced no recovery point and cannot prove stability.
        if not root.is_dir() or root.is_symlink():
            raise
        result[label] = None
    else:
        result[label] = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
print(json.dumps(result))
"""


def wait_for_snapshot_storage(name):
    """Require three identical observations after seeding, before creating a point."""
    previous = None
    consecutive = 0
    changing = set()
    for attempt in range(16):
        if attempt:
            time.sleep(2)
        raw = docker(
            "exec",
            name,
            "python3",
            "-IB",
            "-c",
            STORAGE_SAMPLE,
            "/usr/local/lib/aio-backup.py",
            "/data/aio/gbrain-home",
            "/data/aio/caddy",
            "/source/brain",
        )
        current = json.loads(raw)
        require(
            isinstance(current, dict)
            and set(current) == {"home", "caddy", "brain"}
            and all(
                v is None or (isinstance(v, str) and re.fullmatch("[a-f0-9]{64}", v))
                for v in current.values()
            ),
            "Invalid snapshot inventory",
        )
        changing.update(
            key
            for key, value in current.items()
            if value is None or (previous is not None and previous[key] != value)
        )
        if None in current.values():
            consecutive = 0
        else:
            consecutive = consecutive + 1 if current == previous else 1
        if consecutive == 3:
            print(
                "Verified stable GBrain file inventories",
                attempt + 1,
                sorted(changing),
                flush=True,
            )
            return
        previous = current
    raise RuntimeError("GBrain source files did not settle before backup")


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

    if app == GBRAIN:
        docker(
            "run",
            "--rm",
            "--network",
            "none",
            "--entrypoint",
            "sh",
            "-v",
            original["/source/brain"] + ":/source/brain",
            image,
            "-ec",
            r"""
            cd /source/brain
            mkdir notes
            printf '%s\n' '---' 'title: Welcome' 'type: note' '---' '# Welcome' 'Flight plan' > notes/welcome.md
            printf '%s\n' 'station,time' 'alpha,1400' 'bravo,1700' > notes/chart.csv
            git init -q -b main
            git add notes
            git -c user.email=fixture@invalid.local -c user.name=fixture commit -qm fixture
            chown -R 99:100 /source/brain
            """,
        )
    source = boot({**original, **staging})
    if app == GBRAIN:
        wait_for_snapshot_source(source)
    case.seed(source)
    if app == GBRAIN:
        wait_for_snapshot_storage(source)
    print("Creating and verifying populated backup", flush=True)
    for attempt in range(3):
        try:
            point = docker("exec", source, "aio", "backup", "create", timeout=600)
            break
        except RuntimeError as exc:
            if "files changed" not in str(exc) or attempt == 2:
                raise
            print(
                "Backup detected live changes, waiting before fresh snapshot",
                flush=True,
            )
            time.sleep(15)
    require(re.fullmatch("[0-9]{8}T[0-9]{6}Z-manual", point), "Bad point")
    for op in ("verify", "restore"):
        docker("exec", source, "aio", "backup", op, point, timeout=600)
    measure(source, app, "original")
    copy_restore(image, app, point, staging["/restore"], target)
    print("Starting restored application on independent volumes", flush=True)
    restored = boot(target)
    case.check(restored)
    measure(restored, app, "recovered")
    docker("restart", restored)
    wait_ready(restored, app)
    case.check(restored)
    case.edit(restored)
    measure(restored, app, "edited")
    interrupted_transaction(restored, app)
    case.check(restored, True)
    case.check(source)
    measure(restored, app, "restarted")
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
        app = os.environ["APP"]
        require(app in MOUNTS, "Unknown rehearsal")
        exercise(Brain() if app == GBRAIN else Memory(image, stack), image, stack)


if __name__ == "__main__":
    main()
