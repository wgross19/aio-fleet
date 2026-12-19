"""Check packaged first boot, local vector transport and MCP on isolated native runners."""

import json
import os
import platform
import re
import secrets
import sys
import time
import uuid
from contextlib import ExitStack, contextmanager
from functools import partial
from pathlib import Path

from stateful import (
    CERT,
    GBRAIN,
    MOUNTS,
    ORIGIN,
    ORIGINAL_SETUP,
    Brain,
    WriterStatusChanged,
    accept_import,
    diagnostics,
    docker,
    gbrain_refusal,
    gcli,
    keyring_identity,
    mounts,
    page_revision,
    request,
    require,
    review_import,
    rpc_result,
    volumes,
    wait_ready,
)

HOME = "/data/aio/gbrain-home"
ORIGINAL_WRAPPER = "25c3b33e42f32854807ad340b2a870deda8e9e6c"
UNSUPPORTED = (293, 295, 330, 342, 99999)
NOTE = "---\ntitle: Alpine record\ntype: note\n---\n\n# Alpine record\n\nThe ranger tagged a snow finch with amberwing463.\n"
# Reuse the deterministic 768-dimensional fixture. No provider, user text or
# credentials leave the application container. This is transport, not quality.
PROVIDER = r"""
from http.server import HTTPServer
from pathlib import Path

class Local(Provider):
    def parse_request(self):
        Path("/tmp/fixture-request").touch()
        return super().parse_request()

    def do_POST(self):
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size < 1048576 or self.path != "/v1/embeddings":
                raise ValueError
            body = json.loads(self.rfile.read(size))
            if body["model"] != "embeddinggemma":
                raise ValueError
            body["model"] = "fixture-embedding"
            result = reply(self.path,body)
            result["model"] = "embeddinggemma"
            if "task: search result | query: " in json.dumps(body["input"]):
                Path("/tmp/fixture-prefix").touch()
            payload=json.dumps(result).encode()
        except (KeyError, ValueError, TypeError):
            Path("/tmp/fixture-unexpected").touch()
            self.send_error(400)
            return
        self.send_response(200)
        self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

server=HTTPServer(("127.0.0.1",11434),Local)
Path("/tmp/fixture-listening").touch()
server.serve_forever()
"""


def first_status(name, wanted, source="default"):
    path = HOME + "/.gbrain/aio-status.json"
    for _ in range(100):
        data = docker(
            "exec", name, "sh", "-ec", 'if test -s "$1"; then cat "$1"; fi', "_", path
        )
        if data:
            result = json.loads(data)
            if result["state"] == wanted:
                require(result["source"] == source, "Unexpected first-index source")
                return result
            require(
                result["state"]
                not in ("index_incomplete", "recovery_required", "unregistered_mount"),
                "Index or ownership check stopped",
            )
        time.sleep(2)
    raise RuntimeError("Missing first-index receipt")


@contextmanager
def boot(image, paths, env, online=False):
    name = "config-" + secrets.token_hex(10)
    if online:
        env = {**env, "OLLAMA_BASE_URL": "http://127.0.0.1:11434"}
    docker(
        "run",
        "-d",
        "--name",
        name,
        "--network",
        "none",
        "--memory",
        "3g",
        "--memory-swap",
        "3g",
        "--cpus",
        "2",
        *(x for k, v in env.items() for x in ("-e", k + "=" + v)),
        *mounts(paths),
        image,
    )
    try:
        if online:
            program = (
                Path(__file__).with_name("fixture_provider.py").read_text()
                + "\n"
                + PROVIDER
            )
            docker(
                "exec", "-d", "--user", "99:100", name, "python3", "-I", "-c", program
            )
        wait_ready(name, GBRAIN)
        yield name
    except Exception:
        diagnostics(name)
        raise
    finally:
        docker("stop", "--time", "90", name)
        docker("rm", "-v", name)


def writer_snapshot(name, source):
    # Status compares the topology before and after its own inspection.
    # Never retry an administrative action or accept a stale result.
    for attempt in range(3):
        try:
            return json.loads(
                gcli(name, "sources", "writer", "status", source, "--json")
            )
        except WriterStatusChanged:
            if attempt == 2:
                raise
            time.sleep(1)


def source_identity(name, source="default", *, scheduled=False):
    doc = writer_snapshot(name, source)
    (binding,) = doc["bindings"]
    require(
        binding["local_path"] == "/source/brain"
        and binding["source_id"] == source
        and binding["owner_host_id"] == doc["local_host_id"]
        and binding["state"] == "active"
        and [
            r["state"] for r in doc["onboarding"]["sources"] if r["source_id"] == source
        ]
        == ["ready"],
        "Writer not ready",
    )
    docker(
        "exec",
        name,
        "sh",
        "-ec",
        r"""
        set -- /source/.gbrain-owner-*.json
        test "$#" = 1 && test -s "$1" && test ! -L "$1"
        cmp -s "$1" /data/aio/gbrain-home/.gbrain/persistence/source-parent-reservation.json
    """,
    )
    timer = docker(
        "exec",
        name,
        "sh",
        "-ec",
        "if test -e /run/gbrain-aio/scheduled; then echo yes; else echo no; fi",
    )
    if scheduled is not None:
        require(timer == ("yes" if scheduled else "no"), "Unexpected scheduling policy")
    return (
        doc["brain_id"],
        binding["worktree_id"],
        binding["owner_host_id"],
        docker(
            "exec",
            name,
            "sha256sum",
            CERT,
            HOME + "/.gbrain/config.json",
            HOME + "/.gbrain/persistence/source-parent-reservation.json",
        ),
    )


def client(name, source="default", *, read_only=False):
    data = gcli(
        name,
        "auth",
        "register-client",
        "history-reader" if read_only else "config-check",
        "--source",
        source,
        "--scopes",
        "read" if read_only else "read write",
        "--token-endpoint-auth-method",
        "client_secret_post",
    )
    return [
        re.search(r"Client " + key + r":\s+(\S+)", data)[1] for key in ("ID", "Secret")
    ]


def edit_known_page(name, call, phase, source, root="/source/brain"):
    """Create once and then edit that same mounted document through scoped MCP."""
    slug = "trial-before"
    prior = {"before": "origin812", "after": "first620", "again": "second953"}[phase]
    marker = {"before": "first620", "after": "second953", "again": "third185"}[phase]

    def put(n, text, **params):
        return call(
            n,
            "put_page",
            slug=slug,
            content=NOTE + "\nFlight pinecone779. " + text + "\n",
            source_id=source,
            request_id=str(uuid.uuid4()),
            content_origin="tool_output",
            **params,
        )

    def read(n, expected, absent):
        result = call(n, "get_page", slug=slug, source_id=source, include_content=True)
        require(not result.get("isError"), "Lost scoped page")
        disk = docker("exec", name, "cat", root + "/" + slug + ".md")
        require("amberwing463" in disk and "pinecone779" in disk, "Page changed")
        return page_revision(result, disk, expected, absent)

    if phase == "before":
        require(not put(2, prior).get("isError"), "Scoped MCP creation failed")
    original = read(3, prior, marker)
    updated = put(4, marker, expected_revision=original)
    require(not updated.get("isError"), "Scoped MCP edit failed")
    current = read(5, marker, prior)
    require(current != original, "Scoped MCP revision did not advance")
    stale = put(6, "stale447", expected_revision=original)
    require(
        json.loads(stale["content"][0]["text"]).get("write_error")
        == "revision_conflict"
        and read(7, marker, "stale447") == current,
        "Stale edit did not preserve the current revision",
    )


def connect(name, pair, *, read_only=False, cert=None):
    send = request if cert is None else partial(request, cert=cert)
    start = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "fixture", "version": "1"},
        },
    }
    require(
        send(name, ORIGIN + "/mcp", start)[0] in (401, 403), "MCP open before login"
    )
    code, raw = send(
        name,
        ORIGIN + "/token",
        {
            "grant_type": "client_credentials",
            "client_id": pair[0],
            "client_secret": pair[1],
            "scope": "read" if read_only else "read write",
        },
        form=True,
    )
    require(code == 200, "Scoped OAuth token rejected")
    token = json.loads(raw)["access_token"]
    require(isinstance(token, str) and token, "Empty access token")
    code, raw = send(name, ORIGIN + "/mcp", start, token=token)
    require(
        code == 200 and "tools" in rpc_result(raw, 1)["capabilities"],
        "MCP handshake failed",
    )
    require(
        send(
            name,
            ORIGIN + "/mcp",
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            token=token,
        )[0]
        in (200, 202, 204),
        "MCP initialization failed",
    )

    def call(n, op, **params):
        code, raw = send(
            name,
            ORIGIN + "/mcp",
            {
                "jsonrpc": "2.0",
                "id": n,
                "method": "tools/call",
                "params": {"name": op, "arguments": params},
            },
            token=token,
        )
        require(code == 200, "Unexpected MCP status")
        return rpc_result(raw, n)

    return call


def mcp(name, pair, phase, source="default"):
    call = connect(name, pair)
    edit_known_page(name, call, phase, source)
    check_secondary(name, call)


def check_secondary(name, call, home=HOME):
    def denied_by_scope(reply):
        return (
            reply.get("isError") is True
            and "amberwing463" not in str(reply)
            and json.loads(reply["content"][0]["text"]).get("error")
            == "permission_denied"
        )

    denied = call(
        8, "get_page", slug="sealed-note", source_id="secondary", include_content=True
    )
    require(
        denied_by_scope(denied),
        "Secondary source read did not fail closed",
    )
    blocked = call(
        9,
        "put_page",
        slug="outside-grant",
        source_id="secondary",
        content=NOTE,
        request_id=str(uuid.uuid4()),
        content_origin="tool_output",
    )
    require(
        denied_by_scope(blocked)
        and docker(
            "exec",
            name,
            "gosu",
            "postgres",
            "psql",
            "-XAtq",
            "-d",
            "gbrain",
            "-c",
            "SELECT count(*) FROM pages WHERE slug='outside-grant'",
        )
        == "0",
        "Out-of-scope write succeeded",
    )
    docker(
        "exec",
        name,
        "sh",
        "-ec",
        "test ! -e /source/brain/outside-grant.md && "
        'test ! -e "$1/secondary/outside-grant.md"',
        "_",
        home,
    )


def check_import_pause(name, allow_original):
    require(request(name, ORIGIN + "/health")[0] == 200, "No health during review")
    path = "/usr/local/lib/gbrain_setup.py"
    if (
        allow_original
        and docker("exec", name, "sha256sum", path) == ORIGINAL_SETUP + "  " + path
    ):
        # The original diagnostic fixture predates the HTTP hold. Never allow
        # this exception for any other revision of a verified archive.
        require(request(name, ORIGIN + "/mcp", {})[0] in (401, 403), "MCP open")
        print("Historical diagnostic only. No pending-import HTTP hold", flush=True)
        return
    docker("exec", name, "test", "-f", "/run/gbrain-aio/awaiting-import")
    for route, body in (
        ("/", None),
        ("/.well-known/oauth-authorization-server", None),
        ("/mcp", {}),
        ("/token", {"grant_type": "client_credentials"}),
        ("/health", {}),
    ):
        code, _ = request(name, ORIGIN + route, body, form=route == "/token")
        require(code == 503, "Client API available before import restart")


def plain_import(image, stack, *, allow_original=False):
    """A fresh database must not silently normalize a pre-existing folder."""
    paths = volumes(stack, MOUNTS[GBRAIN])
    env = {
        **Brain().env,
        "POSTGRES_PASSWORD": secrets.token_hex(24),
        "AIO_BACKGROUND_TASKS": "true",
    }
    docker(
        "run",
        "--rm",
        "--network",
        "none",
        "--entrypoint",
        "sh",
        "-v",
        paths["/source/brain"] + ":/source/brain",
        image,
        "-ec",
        "cd /source/brain && echo original >history.md && chown 99:100 . history.md",
    )
    check = r"""
        cd /source/brain
        printf 'original\n' | cmp - history.md
        for marker in ready source path scheduled; do
          test ! -e "/run/gbrain-aio/$marker"
        done
    """
    if not allow_original:
        check += r"""
            test -f history.md && test ! -L history.md || exit 1
            test -z "$(find . -mindepth 1 ! -name history.md -print -quit)"
            test "$(stat -c '%u:%g' history.md)" = 99:100
        """
    reviewed = None
    for restart in (False, True):
        with boot(image, paths, env) as name:
            first_status(name, "awaiting_import", "brain")
            docker("exec", name, "sh", "-ec", check)
            check_import_pause(name, allow_original)
            if not allow_original:
                current = review_import(name, "plain")
                require(
                    current["files"] == 1 and current["bytes"] == len(b"original\n"),
                    "Plain file changed before import",
                )
                if restart:
                    require(
                        current == reviewed, "Plain inventory changed on recreation"
                    )
                    accept_import(name, reviewed)
                else:
                    reviewed = current
                docker("exec", name, "sh", "-ec", check)
                check_import_pause(name, False)
                continue
            receipt = json.loads(
                gcli(
                    name,
                    "sync",
                    "--source",
                    "brain",
                    "--no-pull",
                    "--dry-run",
                    "--no-embed",
                    "--no-extract",
                    "--json",
                )
            )
            require(
                receipt["source_id"] == "brain"
                and receipt["sync_status"] == "dry_run"
                and receipt["added"] == 1
                and receipt["embedded"] == 0,
                "Unexpected import preview",
            )
            if restart:
                docker(
                    "exec",
                    name,
                    "/usr/local/bin/gbrain-first-boot",
                    "--accept-plain-import",
                )
            docker("exec", name, "sh", "-ec", check)
            check_import_pause(name, allow_original)
    # Keep the subsequent indexed state deterministic. Schedules were explicitly
    # requested above to test that they too wait for consent.
    env["AIO_BACKGROUND_TASKS"] = "false"
    with boot(image, paths, env) as name:
        first_status(name, "waiting_for_ollama", "brain")
        source_identity(name, "brain")
        require(request(name, ORIGIN + "/mcp", {})[0] in (401, 403), "MCP not gated")
        require(
            docker(
                "exec",
                name,
                "gosu",
                "postgres",
                "psql",
                "-XAtq",
                "-d",
                "gbrain",
                "-c",
                "SELECT count(*) FROM pages WHERE slug='history' AND source_id='brain' AND compiled_truth LIKE '%original%'",
            )
            == "1",
            "Approved document missing from the selected source",
        )
        print(
            "Verified plain files through two previews and explicit first import",
            flush=True,
        )


def seed_pages(name, home=HOME):
    other = home + "/secondary"
    docker(
        "exec",
        name,
        "gosu",
        "gbrain",
        "sh",
        "-ec",
        'mkdir "$1"; echo secondary >"$1/start.md"',
        "_",
        other,
    )
    gcli(name, "sources", "add", "secondary", "--path", other, "--no-federated")
    for slug, args in (
        ("first-write", ()),
        ("sealed-note", ("--source-id", "secondary")),
    ):
        gcli(
            name,
            "put",
            slug,
            *args,
            "--content-origin",
            "tool_output",
            "--request-id",
            str(uuid.uuid4()),
            stdin=NOTE,
        )
    for path in ("/source/brain/first-write.md", other + "/sealed-note.md"):
        require(
            "amberwing463" in docker("exec", name, "cat", path),
            "Unexpected write placement",
        )


def exercise(image, stack):
    paths = volumes(stack, MOUNTS[GBRAIN])
    env = {
        **Brain().env,
        "POSTGRES_PASSWORD": secrets.token_hex(24),
        "CHAT_MODEL": "old-template:cloud",
    }
    with boot(image, paths, env) as name:
        first_status(name, "waiting_for_ollama")
        docker(
            "exec",
            name,
            "python3",
            "-I",
            "-c",
            r"""
import json, pathlib, sys
cfg = json.loads(pathlib.Path("/data/aio/gbrain-home/.gbrain/config.json").read_text())
sys.exit(0 if cfg.get("embedding_model")=="ollama:embeddinggemma" and
         cfg.get("embedding_dimensions")==768 and not any(cfg.get(k) for k in
         ("chat_model","expansion_model","models")) else 1)
""",
        )
        seed_pages(name)
        keys = client(name)
        mcp(name, keys, "before")
        initial = source_identity(name)
        print(
            "Empty mount, deferred provider, secondary isolation and first scoped write verified",
            flush=True,
        )
    with boot(image, paths, env, online=True) as name:
        receipt = first_status(name, "indexed")
        require(
            receipt["chunks"] >= 2
            and receipt["min_width"] == receipt["max_width"] == 768
            and receipt["missing"] == 0,
            "Incomplete vector coverage",
        )
        require(
            source_identity(name) == initial,
            "Unexpected change in config, TLS or ownership",
        )
        mcp(name, keys, "after")
        result = json.loads(
            gcli(
                name,
                "query",
                "pinecone779",
                "--no-expand",
                "--source",
                "default",
                "--json",
            )
        )
        require(
            any(
                r["source_id"] == "default" and r["slug"] == "trial-before"
                for r in result
            ),
            "Known-document retrieval failed",
        )
        gcli(
            name,
            "query",
            "Which bird did the ranger tag?",
            "--no-expand",
            "--source",
            "default",
            "--json",
        )
        docker("exec", name, "test", "-f", "/tmp/fixture-prefix")
        docker("exec", name, "test", "!", "-e", "/tmp/fixture-unexpected")
        print(
            "Container replacement, scoped OAuth, TLS, prefix, vector coverage and retrieval verified",
            flush=True,
        )


def manual_provider(image, stack, *, keyword=False):
    """An explicit provider key must never initiate an automatic model call."""
    from migration_replay import wait_for_saved_source

    paths = volumes(stack, MOUNTS[GBRAIN])
    env = {
        **Brain().env,
        "POSTGRES_PASSWORD": secrets.token_hex(24),
        "AIO_BACKGROUND_TASKS": "false",
        "EMBEDDING_MODEL": "none" if keyword else "",
        "OLLAMA_API_KEY": secrets.token_hex(24),
    }
    state = "keyword_only" if keyword else "manual_embeddings"
    original = None
    for restart in (False, True):
        with boot(image, paths, env, online=True) as name:
            first_status(name, state)
            wait_for_saved_source(name, paths, state)
            current = source_identity(name)
            if restart:
                require(current == original, "Changed provider or source on restart")
            else:
                original = current
            docker(
                "exec",
                name,
                "sh",
                "-ec",
                "test -f /tmp/fixture-listening && test ! -e /tmp/fixture-request "
                "&& test ! -e /data/aio/gbrain-home/.gbrain/need-first-sync",
            )
    print("Verified no automatic provider requests in", state, flush=True)


# Match the archive wrapper's read-only upgrade gate. A successful MCP write
# can still leave work for the old native server. Never clear a job or a marker.
QUIET_SQL = """
BEGIN READ ONLY;
SELECT NOT EXISTS (
    SELECT FROM public.persistence_requests
    WHERE state IN ('queued','deferred','running','recovering')
        OR recovery IS NOT NULL)
AND NOT EXISTS (
    SELECT FROM public.persistence_effects
    WHERE state IN ('queued','running') OR recovery IS NOT NULL
      OR (state='failed' AND kind IN ('git','embedding')
          AND NOT (data ? 'settled')
          AND data @> '{"parked":[{"error_code":"withdrawal_mirror_failed"}]}'::jsonb))
AND NOT EXISTS (
    SELECT FROM public.persistence_topology_changes
    WHERE state='recovering' OR recovery IS NOT NULL)
AND NOT EXISTS (
    SELECT FROM public.persistence_worktree_refreshes
    WHERE state NOT IN ('completed','aborted'))
AND NOT EXISTS (
    SELECT FROM public.persistence_worktrees WHERE state <> 'active')
AND NOT EXISTS (SELECT FROM public.page_projection_jobs);
ROLLBACK;
"""
FIRST_WORK = """
cd /data/aio/gbrain-home/.gbrain
for marker in need-first-sync need-first-doctor need-graph-backfill; do
    test ! -e "$marker" && test ! -L "$marker" || exit 1
done
"""


def wait_for_upgrade(name):
    from migration_replay import query

    # Only the clean, consolidated fixture. A legacy graph hold is a
    # different recovery path. Never erase or bypass that marker.
    quiet = False
    for _ in range(40):
        docker("exec", name, "sh", "-ec", FIRST_WORK)
        work = query(name, QUIET_SQL, "gbrain")
        require(work in ("t", "f"), "Unknown native work state")
        if quiet and work == "t":
            return
        quiet = work == "t"
        time.sleep(3)
    raise RuntimeError("Prior GBrain work still pending. Preserve the original state.")


def verify_runtime(name, home=HOME):
    from migration_replay import query

    path = home + "/.gbrain/aio-runtime.json"
    docker(
        "exec",
        name,
        "sh",
        "-ec",
        'test -f "$1" && test ! -L "$1" && test "$(stat -c %a "$1")" = 600',
        "_",
        path,
    )
    receipt = json.loads(docker("exec", name, "gosu", "gbrain", "cat", path))
    version = docker("exec", name, "cat", "/opt/gbrain/VERSION")
    schema = query(
        name, "SELECT value FROM public.config WHERE key='version'", "gbrain"
    )
    require(
        re.fullmatch(r"[0-9]+(?:\.[0-9]+){3}", version)
        and re.fullmatch(r"[1-9][0-9]*", schema)
        and receipt == {"native": version, "schema": int(schema)}
        and type(receipt["schema"]) is int,
        "Missing or stale GBrain runtime receipt",
    )


def unsupported_schema(image, stack, revision):
    """Change the version stamp only in a newly generated disposable database."""
    from migration_replay import boot as paused_boot
    from migration_replay import query, wait_for_saved_source

    require(type(revision) is int and revision in UNSUPPORTED, "Invalid test schema")
    paths = volumes(stack, MOUNTS[GBRAIN])
    env = {
        **Brain().env,
        "POSTGRES_PASSWORD": secrets.token_hex(24),
        "EMBEDDING_MODEL": "none",
    }
    with boot(image, paths, env) as name:
        first_status(name, "keyword_only")
        wait_for_saved_source(name, paths)
        verify_runtime(name)
        wait_for_upgrade(name)
        require(
            query(
                name,
                f"UPDATE public.config SET value='{revision}' WHERE key='version' RETURNING value",
                "gbrain",
            )
            == str(revision),
            "Could not seed unsupported schema",
        )
    with paused_boot(GBRAIN, image, paths, env, pause=True) as cid:
        gbrain_refusal(cid, "Unsupported GBrain schema")
    print("Verified rejection of synthetic schema", revision, flush=True)


# The newest public manual image. Use the exact platform objects also replayed
# by gbrain-history.sh. This additional exercise starts with a working named
# source, a deliberate default elsewhere and an already issued client.
HISTORICAL = {
    "amd64": "0a6567426e9fc7c5c3a0948973e09d1e3c7f75b8e8b6b015c7dfef4408a90843",
    "arm64": "b2ee4b25ad067985eb0fde15d4e1eb06f2b38a59302c3d16832bbad565e9c17a",
}


def legacy_identity(name, source, *, scheduled=None):
    return (
        *source_identity(name, source, scheduled=scheduled),
        docker(
            "exec",
            name,
            "gosu",
            "postgres",
            "psql",
            "-XAtq",
            "-v",
            "ON_ERROR_STOP=1",
            "-d",
            "gbrain",
            "-c",
            "SELECT id,local_path,config->>'federated',archived FROM sources ORDER BY id;"
            "SELECT key,value FROM config WHERE key IN ('sources.default','embedding_query_prefix') ORDER BY key",
        ),
    )


def legacy(image, arch, stack, *, allow_original=False):
    old = "dub19/gbrain-aio@sha256:" + HISTORICAL[arch]
    docker("pull", "-q", old)
    require(
        docker("image", "inspect", "-f", "{{.Architecture}}", old) == arch,
        "Wrong historical platform",
    )
    paths = volumes(stack, MOUNTS[GBRAIN])
    env = {**Brain().env, "POSTGRES_PASSWORD": secrets.token_hex(24)}
    source = "my-brain"
    with boot(old, paths, env) as name:
        # Operator setup on disposable volumes. The original wrapper served
        # HTTP with its empty library still unbound. Preserve the parent
        # record issued by GBrain itself before retiring the old container.
        print("Establishing named source on historical image", arch, flush=True)
        docker("exec", name, "chown", "99:100", "/source")
        docker(
            "exec",
            name,
            "gosu",
            "gbrain",
            "sh",
            "-ec",
            r"""
            cd /source/brain
            test ! -e .gbrain-owner.json
            if test ! -d .git; then git init -q -b main; fi
            printf '%s\n' '---' 'title: Origin' 'type: note' '---' '# Origin' > origin.md
            git add origin.md
            git -c user.name=fixture -c user.email=fixture@invalid.local commit -qm origin
            mkdir /data/aio/gbrain-home/secondary
            echo test >/data/aio/gbrain-home/secondary/initial.md
        """,
        )
        gcli(
            name, "sources", "add", source, "--path", "/source/brain", "--no-federated"
        )
        gcli(
            name,
            "sources",
            "add",
            "secondary",
            "--path",
            HOME + "/secondary",
            "--no-federated",
        )
        gcli(name, "sources", "default", "default")
        gcli(name, "config", "set", "embedding_query_prefix", "preserved: ")
        docker(
            "exec",
            name,
            "gosu",
            "gbrain",
            "sh",
            "-ec",
            r"""
            set -- /source/.gbrain-owner-*.json
            test "$#" = 1 && test -s "$1" && test ! -L "$1" || exit 1
            dir=/data/aio/gbrain-home/.gbrain/persistence
            mkdir -p "$dir"
            dest="$dir/source-parent-reservation.json"
            test ! -L "$dest"
            if test ! -e "$dest"; then install -m 600 "$1" "$dest"; fi
            cmp -s "$1" "$dest"
        """,
        )
        gcli(
            name,
            "put",
            "sealed-note",
            "--source-id",
            "secondary",
            "--content-origin",
            "tool_output",
            "--request-id",
            str(uuid.uuid4()),
            stdin=NOTE,
        )
        keys = client(name, source)
        mcp(name, keys, "before", source)
        keyring = keyring_identity(name, seed=True)
        if not allow_original:
            wait_for_upgrade(name)
        before = legacy_identity(name, source)
        print(
            "Verified old client and saved the original writer reservation", flush=True
        )
    saved = {
        **env,
        "SOURCE_NAME": "brain",
        "EMBEDDING_MODEL": "none",
        "CHAT_MODEL": "ignored:cloud",
    }
    for phase in ("after", "again"):
        with boot(image, paths, saved) as name:
            require(
                legacy_identity(name, source, scheduled=allow_original) == before,
                "Legacy configuration or source identity changed",
            )
            if not allow_original:
                verify_runtime(name)
            require(keyring_identity(name) == keyring, "Legacy keyring changed")
            require(
                docker("exec", name, "cat", "/run/gbrain-aio/source") == source,
                "Template name overrode the saved source",
            )
            mcp(name, keys, phase, source)
            if not allow_original:
                from migration_replay import query
                from schema_replay import VERSION, verify

                verify(name, int(query(name, VERSION, "gbrain")), named=True)
            print(
                "Verified old scoped client, saved defaults, writer and new write",
                phase,
                flush=True,
            )


def main(archive_config=None):
    require(
        os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
        and not os.environ.get("DOCKER_HOST")
        and not os.environ.get("DOCKER_CONTEXT"),
        "Requires an isolated native runner",
    )
    arch = {"x86_64": "amd64", "aarch64": "arm64"}[platform.machine()]
    image = docker("image", "inspect", "-f", "{{.Id}}", "gbrain-replay:local")
    require(
        re.fullmatch("sha256:[a-f0-9]{64}", image)
        and docker("image", "inspect", "-f", "{{.Architecture}}", image) == arch,
        "Unexpected native image",
    )
    receipt = Path("candidate.json")
    if archive_config is not None or os.getenv("APP") or receipt.exists():
        require(
            os.getenv("APP") == GBRAIN and archive_config == image,
            "Expected verified GBrain image",
        )
        facts = json.loads(receipt.read_bytes())
        require(
            facts["app"] == GBRAIN
            and facts["platform"] == "linux/" + arch
            and facts["config"] == image
            and re.fullmatch("[a-f0-9]{40}", facts["revision"]),
            "GBrain archive does not match this fixture",
        )
        allow_original = facts["revision"] == ORIGINAL_WRAPPER
    else:
        # Only the original pull request diagnostic lacks the HTTP hold
        # and explicit background opt-in. Identify its actual packaged file.
        path = "/usr/local/lib/gbrain_setup.py"
        allow_original = (
            docker(
                "run",
                "--rm",
                "--network",
                "none",
                "--entrypoint",
                "sha256sum",
                image,
                path,
            )
            == ORIGINAL_SETUP + "  " + path
        )
    print("Testing native configuration", arch, image, flush=True)
    with ExitStack() as stack:
        exercise(image, stack)
    with ExitStack() as stack:
        legacy(image, arch, stack, allow_original=allow_original)
    with ExitStack() as stack:
        plain_import(image, stack, allow_original=allow_original)
    if not allow_original:
        for keyword in (True, False):
            with ExitStack() as stack:
                manual_provider(image, stack, keyword=keyword)
    if archive_config is not None:
        # Reuse the same verified config ID for saved mounts and recovery.
        # The standalone pull request has a separate saved-layout job.
        from migration_replay import gbrain

        gbrain(arch, image)
        if not allow_original:
            for revision in UNSUPPORTED:
                with ExitStack() as stack:
                    unsupported_schema(image, stack, revision)


if __name__ == "__main__":
    main(*sys.argv[1:])
