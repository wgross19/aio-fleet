"""Interrupt GBrain's version writes on generated PostgreSQL storage only."""

import os
import platform
import re
import secrets
import sys
import time
from contextlib import ExitStack

from migration_replay import boot, image, query, seed_brain
from stateful import (
    GBRAIN,
    MOUNTS,
    Brain,
    copy_restore,
    diagnostics,
    docker,
    require,
    volumes,
)

OLD = 343
TARGETS = (350, 351)
NEW = max(TARGETS)
PENDING = range(OLD + 1, NEW + 1)
VERSION = "SELECT value FROM public.config WHERE key='version'"
# An AFTER trigger holds the version write open, after upstream SQL and
# handlers have returned. The next recovery must replay that same revision.
# It works for CREATE INDEX CONCURRENTLY as well as transactional migrations.
INSTRUMENT = """
CREATE FUNCTION public.fleet_pause_version() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
  IF NEW.key='version' AND NEW.value IN ('344','345','346','347','348','349','350','351')
      AND (pg_stat_file('/fleet-stamp-' || NEW.value, true)).isdir THEN
    PERFORM pg_advisory_xact_lock(48374, NEW.value::integer);
    PERFORM pg_sleep(150);
  END IF;
  RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION public.fleet_pause_version() FROM PUBLIC;
CREATE TRIGGER fleet_stamp AFTER UPDATE ON public.config
FOR EACH ROW EXECUTE FUNCTION public.fleet_pause_version()
"""
CLEANUP = """
DROP TRIGGER fleet_stamp ON public.config;
DROP FUNCTION public.fleet_pause_version()
"""
CHECK = """
SELECT count(*) FROM pg_index x JOIN pg_class c ON x.indexrelid=c.oid
WHERE x.indisvalid AND x.indisready AND x.indislive AND c.relnamespace='public'::regnamespace
AND c.relname IN ('persistence_requests_created','persistence_requests_committed_seen',
'op_checkpoints_managed_atoms_page','persistence_requests_pass',
'persistence_requests_atom_run','persistence_effects_unfinished')
"""
TABLES = """
SELECT count(*) FROM pg_class WHERE relkind='r' AND relnamespace='public'::regnamespace
AND relname IN ('model_batches','model_batch_items','model_batch_attempts',
'model_batch_source_grants','people_promotion_receipts','people_candidate_labels')
"""


def marker(revision):
    require(type(revision) is int and revision in PENDING, "Invalid checkpoint")
    return ["--tmpfs", f"/fleet-stamp-{revision}:ro"]


def witness(revision):
    marker(revision)
    return f"""
SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a ON a.pid=l.pid
WHERE l.locktype='advisory' AND l.classid=48374 AND l.objid={revision} AND l.objsubid=2
 AND l.granted AND a.datname='gbrain' AND a.state='active'
 AND a.xact_start IS NOT NULL AND a.wait_event='PgSleep'
 AND ({VERSION})='{revision - 1}'
"""


def stop_at(cid, revision):
    sql = witness(revision)
    for _ in range(110):
        if docker("inspect", "-f", "{{.State.Running}}", cid) != "true":
            break
        try:
            seen = query(cid, sql, "gbrain")
        except RuntimeError:
            time.sleep(1)
            continue
        if seen == "1":
            docker("kill", "--signal=KILL", cid)
            require(
                docker("inspect", "-f", "{{.State.ExitCode}}", cid) == "137",
                "Unexpected exit",
            )
            print("Interrupted uncommitted schema version", revision, flush=True)
            return
        time.sleep(1)
    diagnostics(cid)
    raise RuntimeError(f"Did not observe version write {revision}")


def verify(cid, version):
    require(
        version in (OLD, *TARGETS) and query(cid, VERSION, "gbrain") == str(version),
        "Wrong schema version",
    )
    for sql in (CHECK, TABLES):
        require(
            query(cid, sql, "gbrain") == ("0" if version == OLD else "6"),
            "Unexpected migration objects",
        )
    require(
        query(
            cid, "SELECT count(*) FROM pg_trigger WHERE tgname='fleet_stamp'", "gbrain"
        )
        == "0",
        "Unexpected trigger",
    )

    clock = query(
        cid,
        "SELECT to_regclass('public.conversation_publication_clock') IS NOT NULL",
        "gbrain",
    )
    require(clock == ("t" if version == 351 else "f"), "Unexpected publication clock")


# Use an existing disposable page. Preserve its id and generation across
# recreation. Exercise the positive-sequence constraint in a subtransaction.
CLOCK = """
DO $check$
DECLARE selected_id integer;
BEGIN
    SELECT id INTO STRICT selected_id FROM public.pages ORDER BY id LIMIT 1;
    BEGIN
        INSERT INTO public.conversation_publication_clock(page_id, seq) VALUES (selected_id, 0);
        RAISE EXCEPTION 'Invalid zero generation accepted';
    EXCEPTION WHEN check_violation THEN NULL;
    END;
    INSERT INTO public.conversation_publication_clock(page_id, seq) VALUES (selected_id, 1);
    INSERT INTO public.conversation_publication_clock AS c(page_id, seq)
    VALUES (selected_id, 1) ON CONFLICT (page_id) DO UPDATE SET seq=c.seq+1;
END $check$;
"""
READ_CLOCK = """
SELECT c.page_id FROM public.conversation_publication_clock c
JOIN public.pages p ON c.page_id=p.id
WHERE c.seq=2 AND EXISTS (
  SELECT FROM pg_constraint WHERE conrelid='public.conversation_publication_clock'::regclass
  AND confrelid='public.pages'::regclass AND contype='f' AND confdeltype='c' AND convalidated
)
"""


def publication_clock(cid, previous=None):
    if previous is None:
        query(cid, CLOCK, "gbrain")
    page = query(cid, READ_CLOCK, "gbrain")
    require(
        re.fullmatch("[1-9][0-9]*", page) and (previous is None or page == previous),
        "Missing or changed publication clock",
    )
    return page


def snapshot(cid):
    for attempt in range(3):
        try:
            point = docker("exec", cid, "aio", "backup", "create", timeout=600)
            break
        except RuntimeError as exc:
            if "files changed" not in str(exc) or attempt == 2:
                raise
            time.sleep(15)
    require(re.fullmatch("[0-9]{8}T[0-9]{6}Z-manual", point), "Invalid backup")
    for op in ("verify", "restore"):
        docker("exec", cid, "aio", "backup", op, point, timeout=600)
    return point


def trial(arch, stack, target_schema):
    require(type(target_schema) is int and target_schema in TARGETS, "Invalid schema")
    old = image("previous:local", arch)
    new = image("upgrade:local", arch)
    require(old != new, "Two versions required")
    case = Brain()
    env = {**case.env, "POSTGRES_PASSWORD": secrets.token_hex(24)}
    data, branch, rollback = (volumes(stack, MOUNTS[GBRAIN]) for _ in range(3))
    staging = volumes(stack, ("/backups", "/restore"))
    ids = [*data.values(), *branch.values(), *rollback.values(), *staging.values()]
    require(len(ids) == len(set(ids)), "Overlapping storage")
    seed_brain(old, data)
    with boot(GBRAIN, old, {**data, **staging}, env) as cid:
        case.seed(cid)
        verify(cid, OLD)
        point = snapshot(cid)
    for target in (branch, rollback):
        copy_restore(old, GBRAIN, point, staging["/restore"], target)
    with boot(GBRAIN, old, branch, env) as cid:
        verify(cid, OLD)
        case.check(cid)
        query(cid, INSTRUMENT, "gbrain")
        print("Verified isolated schema 343 backup", flush=True)
    for revision in range(OLD + 1, target_schema + 1):
        with boot(GBRAIN, new, branch, env, extra=marker(revision), pause=True) as cid:
            stop_at(cid, revision)
    for config, paths, version in ((new, branch, target_schema), (old, rollback, OLD)):
        with boot(GBRAIN, config, paths, env) as cid:
            if version == target_schema:
                query(cid, CLEANUP, "gbrain")
            verify(cid, version)
            case.check(cid)
            case.edit(cid)
            if version == 351:
                page = publication_clock(cid)
        with boot(GBRAIN, config, paths, env) as cid:
            verify(cid, version)
            case.check(cid, True)
            if version == 351:
                publication_clock(cid, page)
                print(
                    "Verified positive publication clock and generation after recreation",
                    flush=True,
                )
            print(
                "Verified independent write and recreation on schema",
                version,
                flush=True,
            )
    with boot(GBRAIN, old, data, env) as cid:
        verify(cid, OLD)
        case.check(cid)
        print("Verified unchanged source on schema 343", flush=True)


def main():
    require(
        os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
        and not os.getenv("DOCKER_HOST")
        and not os.getenv("DOCKER_CONTEXT"),
        "Disposable runner required",
    )
    with ExitStack() as stack:
        trial(
            {"x86_64": "amd64", "aarch64": "arm64"}[platform.machine()],
            stack,
            int(sys.argv[1]),
        )


if __name__ == "__main__":
    main()
