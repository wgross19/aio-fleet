"""Destructive rehearsal on fresh container volumes owned by this hosted job only."""

import json
import os
import platform
import re
import secrets
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

import yaml
from stateful import (
    GBRAIN,
    HONCHO,
    MOUNTS,
    Brain,
    Memory,
    copy_restore,
    diagnostics,
    docker,
    mounts,
    require,
    volumes,
    wait_ready,
)

# The app runs its unmodified Alembic code. Only the first upgrade container
# has the marker mount. The advisory lock identifies this exact DDL event.
INSTRUMENT = """
CREATE FUNCTION public.fleet_pause_receipt_creation() RETURNS event_trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF (pg_stat_file('/fleet-interrupt', true)).isdir AND EXISTS (
    SELECT 1 FROM pg_event_trigger_ddl_commands() d
    JOIN pg_class c ON c.oid=d.objid
    WHERE d.classid='pg_class'::regclass AND c.relname='write_receipts'
      AND c.relnamespace='public'::regnamespace AND d.command_tag='CREATE TABLE'
  ) THEN
    PERFORM pg_advisory_xact_lock(16492, 920);
    PERFORM pg_sleep(180);
  END IF;
END $$;
CREATE EVENT TRIGGER fleet_receipt ON ddl_command_end WHEN TAG IN ('CREATE TABLE')
EXECUTE FUNCTION public.fleet_pause_receipt_creation();
"""
WITNESS = """
SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a ON a.pid=l.pid
WHERE l.locktype='advisory' AND l.classid=16492 AND l.objid=920 AND l.objsubid=2
 AND l.granted AND a.datname='honcho' AND a.state='active'
 AND a.xact_start IS NOT NULL AND a.wait_event='PgSleep'
 AND lower(a.query) LIKE '%write_receipts%'
"""
SCHEMA = """
SELECT version_num, to_regclass('public.write_receipts') IS NOT NULL,
 to_regclass('public.write_receipt_entries') IS NOT NULL,
 EXISTS(SELECT 1 FROM information_schema.columns WHERE table_schema='public'
    AND table_name='queue' AND column_name='receipt_id') FROM alembic_version
"""
OLD = "7dbf160eb7c9|f|f|f"
NEW = "f56e3a1e49e8|t|t|t"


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
            docker("stop", "-t", "45", cid)
    finally:
        docker("rm", "-fv", cid)


def interrupt(cid):
    for _ in range(100):
        if docker("inspect", "-f", "{{.State.Running}}", cid) != "true":
            break
        try:
            observed = query(cid, WITNESS)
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
                "Interrupted 920fda077c7e inside CREATE TABLE write_receipts",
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
        query(cid, INSTRUMENT)
    with run(new, data, True) as cid:
        interrupt(cid)
    with run(new, data) as cid:
        require(query(cid, SCHEMA) == NEW, "Upgrade did not reach the expected schema")
        query(
            cid,
            "DROP EVENT TRIGGER fleet_receipt; DROP FUNCTION public.fleet_pause_receipt_creation()",
        )
        case.check(cid)
        case.edit(cid)
    with run(new, data) as cid:
        require(query(cid, SCHEMA) == NEW, "Upgraded schema changed on recreation")
        case.check(cid, True)
        print(
            "Verified 3.8.1 resume at f56e3a1e49e8 and retained new write", flush=True
        )
    with run(old, recovery) as cid:
        require(
            query(cid, SCHEMA) == OLD
            and query(
                cid,
                "SELECT count(*) FROM pg_event_trigger WHERE evtname='fleet_receipt'",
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


def gbrain(arch):
    config = image("previous:local", arch)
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
            explicit = saved.copy()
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
                fingerprint = check(cid)
                query(
                    cid, "CREATE TABLE fleet_layout AS SELECT 301 AS marker", "gbrain"
                )
                docker(
                    "exec",
                    cid,
                    "gosu",
                    "gbrain",
                    "sh",
                    "-ec",
                    "echo first >/source/brain/first.md",
                )
            for number in (1, 2):
                with boot(GBRAIN, config, storage, saved) as cid:
                    require(check(cid) == fingerprint, "Certificate changed")
                    require(
                        query(cid, "SELECT sum(marker) FROM fleet_layout", "gbrain")
                        == ("301" if number == 1 else "603"),
                        "Lost database write",
                    )
                    require(
                        docker(
                            "exec",
                            cid,
                            "gosu",
                            "gbrain",
                            "cat",
                            "/source/brain/first.md",
                        )
                        == "first",
                        "Lost original document",
                    )
                    if number == 1:
                        query(cid, "INSERT INTO fleet_layout VALUES (302)", "gbrain")
                        docker(
                            "exec",
                            cid,
                            "gosu",
                            "gbrain",
                            "sh",
                            "-ec",
                            "echo second >/source/brain/second.md",
                        )
                    else:
                        require(
                            docker(
                                "exec",
                                cid,
                                "gosu",
                                "gbrain",
                                "cat",
                                source + "/second.md",
                            )
                            == "second",
                            "Lost new document",
                        )
            print("Verified saved mounts", *revisions, flush=True)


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
