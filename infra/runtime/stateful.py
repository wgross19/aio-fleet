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
LEGACY_BACKUP = "e88c3863fe1ef6502c530408d7d7a5f277d1a9b73bb64efd916fbfc6c0b4cc26"
FIRST_BOOT = "/usr/local/bin/gbrain-first-boot"
ORIGINAL_SETUP = "7b392f1ced1819dfc25a938dad811c317ba8d5257efd869fd09d545e9896d743"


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


def request(name, url, body=None, *, token=None, form=False, cert=CERT):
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
        args += ["--cacert", cert, "-H", "Accept: application/json, text/event-stream"]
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


GBRAIN_HELD = r"""
for path in /run/gbrain-aio-clients-ready /run/gbrain-aio-schema-ready \
            /run/gbrain-aio/ready /run/gbrain-aio/verified /run/gbrain-aio/scheduled; do
    test ! -e "$path" && test ! -L "$path" || exit 1
done
cert="$1"
probe() {
    status=$(curl -q -sS --noproxy '*' --max-time 3 --cacert "$cert" \
        -o /dev/null -w '%{http_code}' -X "$1" "$2") || {
        # Only a failed connection to the literal loopback listener is closed.
        # TLS, timeouts, missing curl and other errors must fail qualification.
        test "$?" = 7 && test "$status" = 000 || exit 1
        echo closed
        return
    }
    echo "$status"
}
test "$(probe GET http://127.0.0.1:3131/health)" = closed
case "$(probe GET "$2/health")" in
    closed|502|503) ;;
    *) exit 1 ;;
esac
for path in mcp token; do
    case "$(probe POST "$2/$path")" in
        closed|503) ;;
        *) exit 1 ;;
    esac
done
"""


def gbrain_refusal(cid, message):
    """A blocked database may still have a live HTTPS proxy. Never print logs."""
    for _ in range(100):
        logs = subprocess.run(
            ["docker", "logs", "--tail", "300", cid],
            capture_output=True,
            check=True,
            timeout=15,
        )
        running = docker("inspect", "-f", "{{.State.Running}}", cid)
        require(running in ("true", "false"), "Unknown container state")
        if message.encode() in logs.stdout + logs.stderr:
            if running == "true":
                docker("exec", cid, "sh", "-ec", GBRAIN_HELD, "_", CERT, ORIGIN)
            return
        if running == "false":
            break
        time.sleep(1)
    raise RuntimeError("Expected startup refusal was absent")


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
        legacy=false
        helper=/usr/local/lib/aio-backup.py
        if test "$(sha256sum "$helper")" = "LEGACY_DIGEST  $helper"; then
            # Only the immutable historical diagnostic fixture lacks owner proof.
            if grep -qF -- '--review-import' /usr/local/lib/gbrain_setup.py; then exit 1; fi
            legacy=true
        else
            test "$(stat -c '%U:%G' postgres/PG_VERSION)" = 'postgres:postgres'
            test "$(stat -c '%U:%G' state/.gbrain/config.json)" = 'gbrain:users'
            test "$(stat -c '%u:%g:%a' state/.fixture-owner)" = '13579:13680:640'
            test "$(stat -c '%u:%g:%a' brain/.gbrain-owner.json)" = '99:100:600'
        fi
        mkdir -p /data/aio/data
        cp -a postgres /data/aio/data/postgres
        cp -a state /data/aio/gbrain-home
        cp -a caddy /data/aio/caddy
        cp -a brain/. /source/brain/
        if "$legacy"; then
            # Schema 1 staging lost ownership. Only repair known fixture owners
            # on separate, previously empty, disposable destination volumes.
            chown -R --no-dereference postgres:postgres /data/aio/data/postgres
            chown -R --no-dereference gbrain:users /data/aio/gbrain-home
            chown -R --no-dereference 99:100 /source/brain
        else
            test "$(stat -c '%u:%g:%a' /data/aio/gbrain-home/.fixture-owner)" = '13579:13680:640'
        fi
        test "$(stat -c '%U:%G' /data/aio/data/postgres/PG_VERSION)" = 'postgres:postgres'
        test "$(stat -c '%U:%G' /data/aio/gbrain-home/.gbrain/config.json)" = 'gbrain:users'
        test "$(stat -c '%u:%g:%a' /source/brain/.gbrain-owner.json)" = '99:100:600'
        """.replace("LEGACY_DIGEST", LEGACY_BACKUP)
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


def keyring_identity(name, *, seed=False):
    """Issue a disposable native key without putting secrets in test documents."""
    if seed:
        # Test-only setup. The shipping wrapper never imports upstream internals.
        docker(
            "exec",
            name,
            "gosu",
            "gbrain",
            "env",
            "GBRAIN_HOME=/data/aio/gbrain-home",
            "bun",
            "-e",
            'import {currentKey} from "/opt/gbrain/src/core/secret-store/keyring.ts"; '
            "if (!currentKey({create:true})?.id) process.exit(1)",
        )
    report = json.loads(gcli(name, "secrets", "key", "status", "--json"))
    current = report["current"]
    require(
        report["origin"] == "keyring"
        and isinstance(current, str)
        and re.fullmatch("[a-f0-9]{16}", current)
        and report["missing"] == []
        and [key["id"] for key in report["keys"] if key["readable"] and key["mode_ok"]]
        == [current],
        "Unreadable native secret key",
    )
    root = "/data/aio/gbrain-home/.gbrain/secret-store/keys/"
    return docker(
        "exec",
        name,
        "gosu",
        "gbrain",
        "sh",
        "-ec",
        """test ! -L "$1" && test ! -L "$2" &&
        test "$(stat -c '%u:%g:%a' "$1")" = '99:100:600' &&
        sha256sum "$1" "$2" """,
        "_",
        root + current + ".key",
        root + "current",
    )


def stage_identity(name, point):
    """Independently verify all staged attributes before any installation."""
    require(re.fullmatch(r"\d{8}T\d{6}Z-manual", point), "Unexpected recovery point")
    helper = "/usr/local/lib/aio-backup.py"
    if docker("exec", name, "sha256sum", helper) == LEGACY_BACKUP + "  " + helper:
        print("Historical schema 1 fixture has no owner evidence", flush=True)
        return
    docker(
        "exec",
        name,
        "python3",
        "-IB",
        "-c",
        r"""
import json, stat, sys
from pathlib import Path
point = sys.argv[1]
stage = Path("/restore") / point
meta = Path("/backups/gbrain-aio") / point / "manifest.json"
doc = json.loads(meta.read_bytes())
assert doc["schema"] == 2 and doc["app"] == "gbrain-aio" and doc["id"] == point
observed = {}
for path in [stage, *stage.rglob("*")]:
    s = path.lstat()
    assert stat.S_ISDIR(s.st_mode) or (stat.S_ISREG(s.st_mode) and s.st_nlink == 1)
    observed[str(path.relative_to(stage))] = [s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode)]
assert observed == doc["attributes"] and set(observed) == {".", *doc["files"]}
assert observed["state/.fixture-owner"] == [13579,13680,0o640]
for root, src in (("state","/data/aio/gbrain-home"),("brain","/source/brain"),("caddy","/data/aio/caddy")):
    for key in observed:
        if key == root or key.startswith(root + "/"):
            st = (Path(src) / Path(key).relative_to(root)).lstat()
            assert observed[key] == [st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode)]
""",
        point,
    )
    print("Verified staged GBrain ownership, groups and modes", flush=True)


# Synthetic vectors in an isolated fixture schema. Never alter the installed
# extension, rebuild a live index or touch GBrain's native application tables.
VECTOR_ROWS = """
SELECT i AS id, i % 2 = 1 AS visible,
       (ARRAY[1::real, i::real / 64::real] || array_fill(0::real, ARRAY[766]))::vector(768) AS embedding
FROM generate_series(0,63) AS s(i)
"""
VECTOR_QUERY = """
SELECT id FROM fleet_vector.samples WHERE visible
ORDER BY embedding <=> (ARRAY[1::real] || array_fill(0::real, ARRAY[767]))::vector(768)
LIMIT 4
"""


def vector_identity(name, *, seed=False):
    """Check the old catalog and physical HNSW index under the loaded library."""
    if re.fullmatch(r"[0-9a-f]{64}", name):
        require(
            re.fullmatch(
                r"/replay-[0-9a-f]{24}", docker("inspect", "-f", "{{.Name}}", name)
            ),
            "Expected disposable GBrain replay",
        )
    else:
        require(
            re.fullmatch(r"(?:restore-[0-9a-f]{24}|history-[0-9a-f]{20})", name),
            "Expected disposable GBrain fixture",
        )

    def run(sql):
        return docker(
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
            sql,
        )

    if seed:
        run(f"""
        BEGIN;
        CREATE SCHEMA fleet_vector;
        CREATE TABLE fleet_vector.samples AS {VECTOR_ROWS};
        CREATE INDEX probe_cosine ON fleet_vector.samples USING hnsw (embedding vector_cosine_ops);
        ANALYZE fleet_vector.samples;
        COMMIT;
        """)
    row = run(f"""
        WITH expected AS ({VECTOR_ROWS})
        SELECT installed_version, default_version,
            (SELECT count(*) FROM fleet_vector.samples),
            (SELECT count(DISTINCT e.id) FROM expected e JOIN fleet_vector.samples s USING (id)
              WHERE e.visible = s.visible AND e.embedding = s.embedding),
            (SELECT count(*) FROM pg_index i
             JOIN pg_class c ON c.oid=i.indexrelid
             JOIN pg_namespace n ON n.oid=c.relnamespace
             JOIN pg_am a ON a.oid=c.relam
             WHERE n.nspname IN ('public','fleet_vector') AND a.amname IN ('hnsw','gin')
               AND NOT (i.indisvalid AND i.indisready AND i.indislive))
          FROM pg_available_extensions WHERE name='vector'
    """)
    require(
        re.fullmatch(r"\d+\.\d+\.\d+\|\d+\.\d+\.\d+\|64\|64\|0", row),
        "Missing pgvector, invalid index or changed vector data",
    )
    installed, available = row.split("|")[:2]
    for indexed in (False, True):
        setting = (
            "SET LOCAL enable_seqscan=off; SET LOCAL hnsw.ef_search=100;"
            if indexed
            else "SET LOCAL enable_indexscan=off; SET LOCAL enable_bitmapscan=off; SET LOCAL enable_indexonlyscan=off;"
        )
        # The nearest point (0) is deliberately filtered out. Require real
        # execution of both plans, not two copies of a sequential scan.
        raw = run(f"""
            BEGIN READ ONLY;
            {setting}
            EXPLAIN (ANALYZE, FORMAT JSON, TIMING OFF) {VECTOR_QUERY};
            SELECT array_agg(id) FROM ({VECTOR_QUERY}) AS hits;
            COMMIT;
        """)
        plan, _, ids = raw.rpartition("\n")
        nodes = [json.loads(plan)[0]["Plan"]]
        scans = []
        while nodes:
            node = nodes.pop()
            if node.get("Relation Name") == "samples" and node["Actual Loops"] > 0:
                scans.append((node["Node Type"], node.get("Index Name")))
            nodes.extend(node.get("Plans", ()))
        require(
            scans == [("Index Scan", "probe_cosine") if indexed else ("Seq Scan", None)]
            and ids == "{1,3,5,7}",
            "Unexpected filtered pgvector results or query plan",
        )
    print(
        "Verified filtered pgvector exact and HNSW, installed",
        installed,
        "available",
        available,
        flush=True,
    )
    return installed


class Brain:
    app = GBRAIN
    network = "none"
    extra = ()

    def __init__(self):
        self.mixed = False
        self.env = {
            "AIO_APPDATA": "/data/aio",
            "GBRAIN_LAN_BIND": "127.0.0.1",
            "GBRAIN_PUBLIC_URL": ORIGIN,
            "POSTGRES_USER": "gbrain",
            "POSTGRES_DB": "gbrain",
            "GBRAIN_ADMIN_BOOTSTRAP_TOKEN": secrets.token_hex(24),
        }

    def seed(self, name):
        helper = "/usr/local/lib/aio-backup.py"
        self.mixed = (
            docker("exec", name, "sha256sum", helper) != LEGACY_BACKUP + "  " + helper
        )
        if self.mixed:
            # Do not manufacture a successful setup in the backup fixture.
            # The packaged first boot must already have restored both records.
            docker(
                "exec",
                name,
                "gosu",
                "gbrain",
                "sh",
                "-ec",
                """
                cd /run/gbrain-aio
                test "$(cat ready)" = brain
                test "$(cat source)" = brain
                test ! -e awaiting-import && test ! -L awaiting-import || exit 1
                test -f /run/gbrain-aio-clients-ready
                set -- /source/.gbrain-owner-*.json
                test "$#" = 1 && test -s "$1" && test ! -L "$1" || exit 1
                dest=/data/aio/gbrain-home/.gbrain/persistence/source-parent-reservation.json
                test -f "$dest" && test ! -L "$dest" || exit 1
                cmp -s "$1" "$dest"
                """,
            )
        else:
            # Only the historical fixture used an unwritable /source parent.
            docker("exec", name, "chown", "99:100", "/source")
            docker("exec", name, "bash", FIRST_BOOT, timeout=420)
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
            fixture="$1"
            set -- /source/.gbrain-owner-*.json
            test "$#" = 1 && test -s "$1" && test ! -L "$1" || exit 1
            dest=/data/aio/gbrain-home/.gbrain/persistence/source-parent-reservation.json
            test ! -L "$dest"
            if test "$fixture" = legacy && test ! -e "$dest"; then install -m 600 "$1" "$dest"; fi
            cmp -s "$1" "$dest"
        """,
            "_",
            "current" if self.mixed else "legacy",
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
        self.keyring = keyring_identity(name, seed=True)
        self.keyring_container = name
        if self.mixed:
            docker(
                "exec",
                name,
                "install",
                "-o",
                "13579",
                "-g",
                "13680",
                "-m",
                "0640",
                "/dev/null",
                "/data/aio/gbrain-home/.fixture-owner",
            )
        self.check(name)

    def check(self, name, edited=False):
        if self.mixed:
            require(
                docker(
                    "exec",
                    name,
                    "stat",
                    "-c",
                    "%u:%g:%a",
                    "/data/aio/gbrain-home/.fixture-owner",
                )
                == "13579:13680:640",
                "Mixed GBrain home owner changed",
            )
        require(
            docker("exec", name, "sha256sum", "/source/brain/notes/chart.csv").split()[
                0
            ]
            == hashlib.sha256(CHART).hexdigest(),
            "Chart bytes changed",
        )
        if name != self.keyring_container:
            require(keyring_identity(name) == self.keyring, "Secret keyring changed")
            self.keyring_container = name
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


# Independent of the packaged review digest. Include untracked and ignored
# files, directories, history, permissions and hidden Git metadata.
GIT_INVENTORY = """
import hashlib, os, stat, subprocess
from pathlib import Path
root = Path("/source/brain")
head = subprocess.check_output(
    ["git", "--no-optional-locks", "-C", str(root), "rev-parse", "HEAD"], text=True
).strip()
h = hashlib.sha256()
for item in [root, *sorted(root.rglob("*"))]:
    info = item.lstat()
    if stat.S_ISREG(info.st_mode):
        value = hashlib.sha256(item.read_bytes()).hexdigest()
    elif stat.S_ISDIR(info.st_mode):
        value = None
    else:
        raise ValueError("Unexpected fixture entry")
    h.update(repr((os.fsencode(item.relative_to(root)), info.st_uid, info.st_gid,
                   info.st_mode, info.st_mtime_ns, value)).encode())
print(head, h.hexdigest())
"""


def seed_brain(config, paths):
    """Prepare only the new disposable source for Brain.seed."""
    identity = docker(
        "run",
        "--rm",
        "--network",
        "none",
        "--entrypoint",
        "sh",
        "-v",
        paths["/source/brain"] + ":/source/brain",
        config,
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
        gosu gbrain python3 -IB -c "$1"
        """,
        "_",
        GIT_INVENTORY,
    )
    require(
        re.fullmatch("[a-f0-9]{40} [a-f0-9]{64}", identity),
        "Missing generated Git identity",
    )
    return identity


# HTTP readiness precedes graph extraction and the doctor's atomic file
# replacements. This fresh, tracked, offline fixture has no Ollama endpoint.
# Its sync marker intentionally remains pending until a provider is configured.
FIRST_BOOT_RECEIPT = """
if test -f /run/gbrain-aio/awaiting-import; then
    echo review
    exit 0
fi
if test ! -e "$1/gbrain_index.py" && test ! -e "$1/gbrain_setup.py"; then
    echo legacy
    exit 0
fi
test -f "$1/gbrain_index.py" && test -f "$1/gbrain_setup.py" || exit 1
cd "$2"
if test -s aio-status.json && { test "${3:-}" = empty || test -f graph-backfill.done; } &&
   test -f first-doctor.done &&
   test -s last-doctor.json && test ! -e last-doctor.json.tmp &&
   test ! -e need-graph-backfill && test ! -e need-first-doctor; then
    cat aio-status.json
fi
"""


def unclaimed_import(name):
    docker(
        "exec",
        name,
        "sh",
        "-ec",
        """
        for path in /source/brain/.gbrain-owner.json /source/.gbrain-owner-*.json \
                      /source/brain/.gbrain-managed /run/gbrain-aio/ready \
                      /run/gbrain-aio/source /run/gbrain-aio/scheduled /run/gbrain-aio/verified; do
            test ! -e "$path" && test ! -L "$path" || exit 1
        done
    """,
    )
    require(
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
            "SELECT (SELECT count(*) FROM pages), count(*) FROM sources "
            "WHERE id='brain' OR local_path IN ('/source/brain','/my-brain')",
        )
        == "0|0",
        "Source registration or indexing before consent",
    )
    require(
        request(name, ORIGIN + "/mcp", {})[0] == 503,
        "MCP available before consent restart",
    )


def review_import(name, kind):
    unclaimed_import(name)
    review = json.loads(docker("exec", name, FIRST_BOOT, "--review-import"))
    require(
        review.get("kind") == kind
        and all(
            type(review.get(k)) is int and review[k] > 0 for k in ("files", "bytes")
        )
        and re.fullmatch("[a-f0-9]{64}", review.get("sha256", "")),
        "Missing document inventory",
    )
    return review


def accept_import(name, review):
    require(re.fullmatch("[a-f0-9]{64}", review["sha256"]), "Invalid import digest")
    docker("exec", name, FIRST_BOOT, "--accept-import", review["sha256"])
    unclaimed_import(name)


def wait_for_snapshot_source(name, identity, before_restart=None):
    """Quiesce only the restore fixture before seeding a new page."""
    original = None

    def unchanged():
        require(
            docker(
                "exec", name, "gosu", "gbrain", "python3", "-IB", "-c", GIT_INVENTORY
            )
            == identity,
            "Git data or permissions changed before consent restart",
        )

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
        if raw == "review":
            require(original is None, "Consent did not survive restart")
            original = identity.split()[0]
            unchanged()
            review = review_import(name, "git")
            require(review_import(name, "git") == review, "Changed Git inventory")
            unchanged()
            accept_import(name, review)
            unchanged()
            if before_restart:
                before_restart()
            docker("restart", "-t", "45", name)
            wait_ready(name, GBRAIN)
            continue
        if raw:
            report = json.loads(raw)
            require(
                report.get("state") == "waiting_for_ollama"
                and report.get("source") == "brain",
                "Unexpected GBrain restore fixture state or source",
            )
            if original:
                docker(
                    "exec",
                    name,
                    "gosu",
                    "gbrain",
                    "git",
                    "-C",
                    "/source/brain",
                    "merge-base",
                    "--is-ancestor",
                    original,
                    "HEAD",
                )
            else:
                script = "/usr/local/lib/gbrain_setup.py"
                require(
                    docker("exec", name, "sha256sum", script)
                    == ORIGINAL_SETUP + "  " + script,
                    "Git import skipped explicit review",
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
        identity = seed_brain(image, original)
    source = boot({**original, **staging})
    if app == GBRAIN:
        wait_for_snapshot_source(source, identity)
    case.seed(source)
    if app == GBRAIN:
        vector = vector_identity(source, seed=True)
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
    if app == GBRAIN:
        stage_identity(source, point)
    measure(source, app, "original")
    copy_restore(image, app, point, staging["/restore"], target)
    print("Starting restored application on independent volumes", flush=True)
    restored = boot(target)
    case.check(restored)
    if app == GBRAIN:
        require(vector_identity(restored) == vector, "Restored pgvector changed")
    measure(restored, app, "recovered")
    docker("restart", restored)
    wait_ready(restored, app)
    case.check(restored)
    case.edit(restored)
    measure(restored, app, "edited")
    interrupted_transaction(restored, app)
    case.check(restored, True)
    case.check(source)
    if app == GBRAIN:
        for instance in (restored, source):
            require(vector_identity(instance) == vector, "Installed pgvector changed")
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
