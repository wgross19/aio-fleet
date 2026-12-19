"""Destructive rehearsal on fresh container volumes owned by this hosted job only."""

import json
import os
import platform
import re
import secrets
import time
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path

from stateful import (
    FIRST_BOOT_RECEIPT,
    GBRAIN,
    HONCHO,
    MOUNTS,
    Brain,
    Memory,
    copy_restore,
    diagnostics,
    docker,
    gcli,
    mounts,
    page_revision,
    require,
    seed_brain,
    volumes,
    wait_for_snapshot_source,
    wait_ready,
)

# One statement per upstream Alembic revision. The target is selected from
# these constants only. No upstream command output enters the SQL.
BOUNDARIES = {
    "b7c1d9e4a2f6": ("ALTER TABLE", "tenants", "drop column%tier"),
    "b8c2e4f1a9d3": ("CREATE TABLE", "ingest_suggestions", ""),
    "920fda077c7e": ("CREATE TABLE", "write_receipts", ""),
    "c4d9e1a7b2f6": ("CREATE TABLE", "ingest_sync_states", ""),
    "34f66b471abf": (
        "ALTER TABLE",
        "ingest_suggestions",
        "validate constraint%ck_ingest_suggestions_kind_valid",
    ),
    "f56e3a1e49e8": ("CREATE TABLE", "ingest_decisions", ""),
}


def statements(revision):
    tag, table, clause = BOUNDARIES[revision]
    pattern = f"%{table}%{clause}%"
    # The PostgreSQL trigger runs at the end of the requested DDL inside
    # the transaction. Only the interrupted boot has the marker mount.
    instrument = f"""
CREATE FUNCTION public.fleet_pause_ddl() RETURNS event_trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF (pg_stat_file('/fleet-interrupt', true)).isdir
     AND lower(current_query()) LIKE '{pattern}' AND EXISTS (
    SELECT 1 FROM pg_event_trigger_ddl_commands() d
    JOIN pg_class c ON c.oid=d.objid
    WHERE d.classid='pg_class'::regclass AND c.relname='{table}'
      AND c.relnamespace='public'::regnamespace AND d.command_tag='{tag}'
  ) THEN
    PERFORM pg_advisory_xact_lock(16492, 920);
    PERFORM pg_sleep(180);
  END IF;
END $$;
CREATE EVENT TRIGGER fleet_interruption ON ddl_command_end WHEN TAG IN ('{tag}')
EXECUTE FUNCTION public.fleet_pause_ddl();
"""
    witness = f"""
SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a ON a.pid=l.pid
WHERE l.locktype='advisory' AND l.classid=16492 AND l.objid=920 AND l.objsubid=2
 AND l.granted AND a.datname='honcho' AND a.state='active'
 AND a.xact_start IS NOT NULL AND a.wait_event='PgSleep'
 AND lower(a.query) LIKE '{pattern}'
"""
    return instrument, witness


SCHEMA = """
SELECT version_num, to_regclass('public.write_receipts') IS NOT NULL,
 to_regclass('public.write_receipt_entries') IS NOT NULL,
 EXISTS(SELECT 1 FROM information_schema.columns WHERE table_schema='public'
    AND table_name='queue' AND column_name='receipt_id'),
 EXISTS(SELECT 1 FROM information_schema.columns WHERE table_schema='public'
    AND table_name='tenants' AND column_name='tier'),
 to_regclass('public.ingest_suggestions') IS NOT NULL,
 to_regclass('public.ingest_sync_states') IS NOT NULL,
 EXISTS(SELECT 1 FROM pg_constraint WHERE conrelid=to_regclass('public.ingest_suggestions')
    AND conname='ck_ingest_suggestions_kind_valid' AND convalidated
    AND pg_get_constraintdef(oid) LIKE '%noisy_session%'),
 to_regclass('public.ingest_decisions') IS NOT NULL FROM alembic_version
"""
OLD = "7dbf160eb7c9|f|f|f|t|f|f|f|f"
NEW = "f56e3a1e49e8|t|t|t|f|t|t|t|t"


def query(name, sql, db="honcho"):
    return docker(
        "exec",
        name,
        "gosu",
        "postgres",
        "psql",
        "-AtqX",
        "-d",
        db,
        "-v",
        "ON_ERROR_STOP=1",
        "-c",
        sql,
    )


def image(ref, arch):
    config = docker("image", "inspect", "-f", "{{.Id}}", ref)
    require(
        re.fullmatch("sha256:[0-9a-f]{64}", config)
        and docker("image", "inspect", "-f", "{{.Architecture}}", config) == arch,
        "Wrong native image",
    )
    print("Image", ref, arch, config, flush=True)
    return config


def mount_flags(paths):
    return mounts(
        {
            path + (":ro" if path == "/session-logs" else ""): volume
            for path, volume in paths.items()
        }
    )


def verify_mounts(paths, actual):
    targets = {m["Destination"]: m for m in actual}
    for path, volume in paths.items():
        m = targets.get(path, {})
        require(
            m.get("Type") == "volume"
            and m.get("Name") == volume
            and m.get("RW") is (path != "/session-logs"),
            "Unexpected volume or write mode",
        )


@contextmanager
def boot(app, config, paths, env, network="none", extra=(), pause=False):
    name = "replay-" + secrets.token_hex(12)
    flags = [item for key, val in env.items() for item in ("-e", key + "=" + val)]
    cid = docker(
        "run",
        "-d",
        "--name",
        name,
        "--network",
        network,
        "--cpus",
        "2",
        "--memory",
        "3g",
        "--memory-swap",
        "3g",
        *flags,
        *mount_flags(paths),
        *extra,
        config,
    )
    require(re.fullmatch("[0-9a-f]{64}", cid), "Missing owned container")
    try:
        require(
            docker("inspect", "-f", "{{.Image}}", cid) == config,
            "Different running image",
        )
        verify_mounts(
            paths, json.loads(docker("inspect", "-f", "{{json .Mounts}}", cid))
        )
        if not pause:
            if app == GBRAIN:
                wait_brain(name, paths)
            else:
                wait_ready(name, app)
        yield cid
        if not pause:
            docker("stop", "-t", "90" if app == GBRAIN else "45", cid)
    finally:
        docker("rm", "-fv", cid)


def interrupt(cid, revision):
    _, witness = statements(revision)
    for _ in range(100):
        if docker("inspect", "-f", "{{.State.Running}}", cid) != "true":
            break
        try:
            observed = query(cid, witness)
        except RuntimeError:
            time.sleep(1)
            continue
        if observed == "1":
            docker("kill", "--signal=KILL", cid)
            require(
                docker("inspect", "-f", "{{.State.ExitCode}}", cid) == "137",
                "Expected abrupt exit",
            )
            print(
                "Interrupted",
                revision,
                "inside",
                *BOUNDARIES[revision][:2],
                flush=True,
            )
            return
        time.sleep(1)
    diagnostics(cid)
    raise RuntimeError("Did not witness the targeted Alembic transaction")


def honcho(arch, stack):
    old = image("previous:local", arch)
    new = image("upgrade:local", arch)
    require(old != new, "Two versions required")
    case = Memory(old, stack)
    env = {**case.env, "POSTGRES_PASSWORD": secrets.token_hex(24)}
    data = volumes(stack, MOUNTS[HONCHO])
    recovery = volumes(stack, MOUNTS[HONCHO])
    staging = volumes(stack, ("/backups", "/restore"))
    names = [*data.values(), *recovery.values(), *staging.values()]
    require(len(set(names)) == len(names), "Overlapping storage")

    def run(config, paths, pause=False):
        extra = [*case.extra]
        if pause:
            extra += ["--tmpfs", "/fleet-interrupt:ro"]
        return boot(HONCHO, config, paths, env, case.network, extra, pause)

    with run(old, {**data, **staging}) as cid:
        case.seed(cid)
        require(query(cid, SCHEMA) == OLD, "Unexpected starting schema")
        point = docker("exec", cid, "aio", "backup", "create", timeout=600)
        require(re.fullmatch("[0-9]{8}T[0-9]{6}Z-manual", point), "Invalid point")
        for op in ("verify", "restore"):
            docker("exec", cid, "aio", "backup", op, point, timeout=600)
        copy_restore(old, HONCHO, point, staging["/restore"], recovery)
        print("Verified clean pre-upgrade backup at 7dbf160eb7c9", flush=True)
    # One fresh copy per interruption point. Starting each attempt at
    # the same revision prevents a previous successful retry masking a fault.
    for revision in BOUNDARIES:
        with ExitStack() as attempt:
            branch = volumes(attempt, MOUNTS[HONCHO])
            require(
                set(names).isdisjoint(branch.values()),
                "Reused backup or source storage",
            )
            copy_restore(old, HONCHO, point, staging["/restore"], branch)
            print("Testing revision", revision, flush=True)
            with run(old, branch) as cid:
                require(query(cid, SCHEMA) == OLD, "Unexpected branch schema")
                case.check(cid)
                case.keys = case.keys[:1]
                query(cid, statements(revision)[0])
            with run(new, branch, True) as cid:
                interrupt(cid, revision)
            with run(new, branch) as cid:
                require(
                    query(cid, SCHEMA) == NEW,
                    "Upgrade did not reach the expected schema",
                )
                query(
                    cid,
                    "DROP EVENT TRIGGER fleet_interruption; DROP FUNCTION public.fleet_pause_ddl()",
                )
                case.check(cid)
                case.edit(cid)
            with run(new, branch) as cid:
                require(
                    query(cid, SCHEMA) == NEW, "Upgraded schema changed on recreation"
                )
                case.check(cid, True)
                print(
                    "Verified 3.8.1 resume at f56e3a1e49e8 and retained new write",
                    revision,
                    flush=True,
                )
    with run(old, recovery) as cid:
        require(
            query(cid, SCHEMA) == OLD
            and query(
                cid,
                "SELECT count(*) FROM pg_event_trigger WHERE evtname='fleet_interruption'",
            )
            == "0",
            "Recovery contains upgrade state",
        )
        case.check(cid)
        case.keys = case.keys[:1]
        case.edit(cid)
    with run(old, recovery) as cid:
        require(query(cid, SCHEMA) == OLD, "Original schema changed after recovery")
        case.check(cid, True)
        print(
            "Verified 3.7.0 rollback, independent new write and recreation", flush=True
        )


def layouts():
    import yaml

    doc = yaml.safe_load(Path("tests/fixtures/catalog-history.yml").read_text())[GBRAIN]
    for group in doc["history"]:
        delta = group["delta"]

        def field(key, delta=delta):
            return (
                set(doc["reference"][key]) - set(delta["absent"].get(key, []))
            ) | set(delta["legacy"].get(key, []))

        paths = field("paths")
        split = {"/data/postgres:rw", "/var/lib/gbrain:rw", "/config/caddy:rw"}
        source = "/my-brain" if "/my-brain:rw" in paths else "/source/brain"
        storage = split if "/data/aio:rw" not in paths else {"/data/aio:rw"}
        expected = storage | {source + ":rw"}
        if "/session-logs:ro" in paths:
            expected.add("/session-logs:ro")
        require(
            paths == expected and field("ports") == {"3132:tcp"},
            "Unexpected saved interface",
        )
        yield group["revisions"], sorted(paths), field("variables"), source


def certificate(paths):
    base = "/data/aio/caddy" if "/data/aio" in paths else "/config/caddy"
    return base + "/certs/cert.pem"


def wait_brain(cid, paths):
    for _ in range(90):
        if docker("inspect", "-f", "{{.State.Running}}", cid) != "true":
            break
        try:
            docker(
                "exec",
                cid,
                "curl",
                "-fsS",
                "--max-time",
                "4",
                "--cacert",
                certificate(paths),
                "https://127.0.0.1:3132/health",
            )
            return
        except RuntimeError:
            time.sleep(2)
    diagnostics(cid)
    raise RuntimeError("No trusted HTTPS response")


SAVED = "/data/aio/gbrain-home/.gbrain/persistence/source-parent-reservation.json"


def blocked_write(cid, slug):
    try:
        gcli(
            cid,
            "put",
            slug,
            "--source-id",
            "brain",
            "--request-id",
            str(uuid.uuid4()),
            "--content-origin",
            "tool_output",
            stdin="---\ntitle: Blocked\ntype: note\n---\n\n# Blocked\n\nWrite must be refused.\n",
        )
    except RuntimeError as exc:
        if "'recovery_required'" not in str(exc):
            raise
    else:
        raise RuntimeError("Unsafe write with missing reservation")
    docker("exec", cid, "test", "!", "-e", "/source/brain/" + slug + ".md")
    rows = docker(
        "exec",
        "-i",
        cid,
        "gosu",
        "postgres",
        "psql",
        "-AtqX",
        "-d",
        "gbrain",
        "-v",
        "ON_ERROR_STOP=1",
        "-v",
        "slug=" + slug,
        stdin="SELECT count(*) FROM pages WHERE slug=:'slug' AND source_id='brain';\n",
    )
    require(rows == "0", "Refused write left a database row")


def missing_reservation(config):
    case = Brain()
    env = {**case.env, "POSTGRES_PASSWORD": secrets.token_hex(24)}
    with ExitStack() as stack:
        paths = volumes(stack, MOUNTS[GBRAIN])
        identity = seed_brain(config, paths)
        with boot(GBRAIN, config, paths, env) as cid:
            wait_for_snapshot_source(cid, identity)
            case.seed(cid)
            # Move only the generated fixture's known matching backup out of
            # the persistent volume. Never touch either primary owner record.
            docker("exec", cid, "mv", SAVED, "/tmp/fixture-reservation.json")
        for stage in ("first", "second"):
            with boot(GBRAIN, config, paths, env) as cid:
                case.check(cid)
                blocked_write(cid, "notes/rejected-" + stage)
                docker(
                    "exec",
                    cid,
                    "sh",
                    "-ec",
                    'test ! -e "$1" && test ! -L "$1" && ! ls /source/.gbrain-owner-*.json >/dev/null 2>&1',
                    "check",
                    SAVED,
                )
                case.check(cid)
                print(
                    "Verified missing reservation blocked write without page or file",
                    stage,
                    flush=True,
                )


def saved_home(paths):
    return "/data/aio/gbrain-home" if "/data/aio" in paths else "/var/lib/gbrain"


def wait_for_saved_source(cid, paths, wanted="keyword_only"):
    """An empty installation has no graph to backfill. Its doctor must finish."""
    home = saved_home(paths)
    for _ in range(100):
        raw = docker(
            "exec",
            cid,
            "sh",
            "-ec",
            FIRST_BOOT_RECEIPT,
            "_",
            "/usr/local/lib",
            home + "/.gbrain",
            "empty",
        )
        if raw:
            require(raw != "legacy", "Missing saved layout receipts")
            receipt = json.loads(raw)
            require(
                receipt.get("state") == wanted and receipt.get("source") == "default",
                "Incomplete saved layout seed",
            )
            docker(
                "exec",
                cid,
                "sh",
                "-ec",
                'test ! -e "$1" && test ! -L "$1"',
                "_",
                home + "/.gbrain/need-first-sync",
            )
            return
        time.sleep(2)
    raise RuntimeError("GBrain saved layout did not settle")


def alias_hold(cid, call, home):
    """A remapped root must remain readable but fenced, without a writer transfer."""
    status = json.loads(docker("exec", cid, "cat", home + "/.gbrain/aio-status.json"))
    require(
        status == {"state": "recovery_required", "source": "default"},
        "Remapped source did not enter writer recovery",
    )
    docker(
        "exec",
        cid,
        "sh",
        "-ec",
        """
        test -L /source/brain && test /source/brain -ef /my-brain || exit 1
        cd /run/gbrain-aio
        for flag in ready source path verified scheduled backup-writer.json; do
            test ! -e "$flag" && test ! -L "$flag" || exit 1
        done
        """,
    )
    target = {"source_id": "default", "slug": "trial-before"}
    path = "/my-brain/trial-before.md"

    def read(n):
        result = call(n, "get_page", **target, include_content=True)
        require(not result.get("isError"), "Fenced client lost its original page")
        disk = docker("exec", cid, "cat", path)
        return (
            page_revision(result, disk, "first620", "forbidden982"),
            docker("exec", cid, "sha256sum", path),
        )

    before = read(2)
    denied = call(
        3,
        "put_page",
        **target,
        expected_revision=before[0],
        request_id=str(uuid.uuid4()),
        content_origin="tool_output",
        content="---\ntitle: Alpine record\ntype: note\n---\n\n# Alpine record\n\nforbidden982\n",
    )
    error = json.loads(denied["content"][0]["text"])
    require(
        denied.get("isError") is True
        and error.get("write_error", error.get("error")) == "recovery_required"
        and read(4) == before,
        "Expected writer refusal without page or file changes",
    )


SAVED_SCOPE = """
SELECT client_id FROM public.oauth_clients
WHERE client_name='config-check' AND source_id='default'
 AND deleted_at IS NULL AND scope='read write' AND source_grant IS NULL
 AND federated_read=ARRAY[source_id]::text[] AND grant_types=ARRAY['client_credentials']::text[]
 AND token_endpoint_auth_method='client_secret_post' AND NULLIF(client_secret_hash,'') IS NOT NULL
 AND (SELECT count(*) FROM public.oauth_clients
      WHERE client_name='config-check' AND deleted_at IS NULL)=1
 AND EXISTS (SELECT FROM public.sources WHERE id='default' AND archived IS FALSE
             AND local_path='/source/brain')
 AND EXISTS (SELECT FROM public.pages p JOIN public.sources s ON s.id=p.source_id
             WHERE s.id='secondary' AND s.archived IS FALSE AND s.config->>'federated'='false'
               AND s.local_path='{home}/secondary'
               AND p.slug='sealed-note' AND p.deleted_at IS NULL
               AND p.compiled_truth LIKE '%amberwing463%')
"""


def private_digest(cid, paths):
    path = saved_home(paths) + "/secondary/sealed-note.md"
    return docker(
        "exec",
        cid,
        "sh",
        "-ec",
        'test "$(realpath "$1")" = "$1" && test -f "$1" && sha256sum "$1"',
        "_",
        path,
    ).split()[0]


def saved_client(cid, keys, paths, phase, digest):
    from gbrain_config import check_secondary, connect, edit_known_page

    require(
        query(cid, SAVED_SCOPE.format(home=saved_home(paths)), "gbrain") == keys[0],
        "Missing private page or changed saved source/grant",
    )
    call = connect(cid, keys, cert=certificate(paths))
    home = saved_home(paths)
    if "/my-brain" in paths:
        alias_hold(cid, call, home)
    else:
        edit_known_page(cid, call, phase, "default")
    check_secondary(cid, call, home)
    require(private_digest(cid, paths) == digest, "Private document changed")


def gbrain(arch, archive_config=None):
    from gbrain_config import client, seed_pages

    config = image("previous:local" if archive_config is None else archive_config, arch)
    if archive_config is not None:
        require(config == archive_config, "Wrong GBrain archive config")
    for revisions, paths, variables, source in layouts():
        print("Replaying", revisions[0], paths, flush=True)
        env = {**Brain().env, "POSTGRES_PASSWORD": secrets.token_hex(24)}
        if "SOURCE_NAME" in variables:
            env["SOURCE_NAME"] = "brain"
        saved = {key: value for key, value in env.items() if key in variables}
        require(
            set(saved) == set(env) - ({"AIO_APPDATA"} - variables),
            "Missing required environment",
        )
        with ExitStack() as stack:
            storage = volumes(stack, [p.split(":")[0] for p in paths])
            # This initial, disposable database has no provider. Finish a
            # keyword-only import before trying the historical mount targets.
            # Replacements receive only their original saved settings.
            explicit = {**saved, "EMBEDDING_MODEL": "none"}
            if "/data/aio" in storage:
                explicit["AIO_APPDATA"] = "/data/aio"
                pg = "/data/aio/data/postgres"
                unused = "/data/postgres"
            else:
                pg = "/data/postgres"
                unused = "/data/aio/data/postgres"
            # First seed a known cluster. On recreation use only fields from
            # this catalog interface, discarding all anonymous image volumes.
            seed = dict(storage)
            seed["/source/brain"] = seed.pop(source)

            def check(cid, pg=pg, unused=unused, storage=storage):
                require(
                    query(cid, "SHOW data_directory", "gbrain") == pg, "Wrong cluster"
                )
                docker("exec", cid, "test", "!", "-f", unused + "/PG_VERSION")
                return docker("exec", cid, "sha256sum", certificate(storage)).split()[0]

            with boot(GBRAIN, config, seed, explicit) as cid:
                wait_for_saved_source(cid, seed)
                fingerprint = check(cid)
                query(
                    cid, "CREATE TABLE fleet_layout AS SELECT 301 AS marker", "gbrain"
                )
                seed_pages(cid, saved_home(seed))
                keys = client(cid)
                digest = private_digest(cid, seed)
                saved_client(cid, keys, seed, "before", digest)
            switched = source == "/my-brain"
            for phase in ("after", "again"):
                with boot(GBRAIN, config, storage, saved) as cid:
                    require(check(cid) == fingerprint, "Certificate changed")
                    require(
                        query(cid, "SELECT sum(marker) FROM fleet_layout", "gbrain")
                        == ("301" if switched or phase == "after" else "603"),
                        "Lost database write",
                    )
                    saved_client(cid, keys, storage, phase, digest)
                    if not switched and phase == "after":
                        query(cid, "INSERT INTO fleet_layout VALUES (302)", "gbrain")
            if switched:
                # This seed was never registered at /my-brain. Exercise the
                # original writer again only after restoring its actual path.
                with boot(GBRAIN, config, seed, saved) as cid:
                    require(check(cid) == fingerprint, "Certificate changed")
                    saved_client(cid, keys, seed, "after", digest)
                print(
                    "Recovery only. Alias fenced twice. Original MCP writer restored",
                    *revisions,
                    flush=True,
                )
            else:
                print(
                    "Same-image replacements. Original scoped MCP edits verified",
                    *revisions,
                    flush=True,
                )

    missing_reservation(config)


def main():
    require(
        os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
        and not os.getenv("DOCKER_HOST")
        and not os.getenv("DOCKER_CONTEXT"),
        "Disposable runner required",
    )
    arch = {"x86_64": "amd64", "aarch64": "arm64"}[platform.machine()]
    app = os.environ["APP"]
    require(app in (GBRAIN, HONCHO), "Unknown trial")
    if app == GBRAIN:
        gbrain(arch)
    else:
        with ExitStack() as stack:
            honcho(arch, stack)


if __name__ == "__main__":
    main()
