"""Interrupt GBrain's version writes on generated PostgreSQL storage only."""

import json
import os
import platform
import re
import secrets
import sys
import time
from contextlib import ExitStack

from migration_replay import boot, image, query
from stateful import (
    GBRAIN,
    MOUNTS,
    Brain,
    copy_restore,
    diagnostics,
    docker,
    gcli,
    require,
    seed_brain,
    stage_identity,
    vector_identity,
    volumes,
    wait_for_snapshot_source,
    wait_for_snapshot_storage,
)
from stateful import gbrain_refusal as refusal

OLD = 343
TARGETS = (350, 351, 354, 355, 358, 362, 364)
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
  IF NEW.key='version' AND NEW.value IN ({pending})
      AND (pg_stat_file('/fleet-stamp-' || NEW.value, true)).isdir THEN
    PERFORM pg_advisory_xact_lock(48374, NEW.value::integer);
    PERFORM pg_sleep(150);
  END IF;
  RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION public.fleet_pause_version() FROM PUBLIC;
CREATE TRIGGER fleet_stamp AFTER UPDATE ON public.config
FOR EACH ROW EXECUTE FUNCTION public.fleet_pause_version()
""".format(pending=",".join(f"'{v}'" for v in PENDING))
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

# The small fixture must finish the native Postgres projection inline.
# Larger libraries can legitimately leave it pending for native maintenance.
SEARCH_INDEXES = """
SELECT count(*) FROM pg_index i
WHERE i.indisvalid AND i.indisready AND i.indislive AND (
  (i.indexrelid='public.idx_facts_fts'::regclass
    AND i.indrelid='public.facts'::regclass
    AND pg_get_indexdef(i.indexrelid) LIKE '%ts_delete(%'
    AND pg_get_indexdef(i.indexrelid) LIKE '%tsvector_to_array(%'
    AND pg_get_indexdef(i.indexrelid) LIKE '%entity_slug%')
 OR (i.indexrelid='public.pages_source_lower_path_idx'::regclass
    AND i.indrelid='public.pages'::regclass
    AND pg_get_indexdef(i.indexrelid) LIKE '%source_id%lower(%replace%source_path%chr(92)%'
    AND pg_get_expr(i.indpred, i.indrelid) LIKE '%source_path IS NOT NULL%')
 OR (i.indexrelid='public.idx_chunk_fts_l8b'::regclass
    AND i.indrelid='public.chunk_fts'::regclass
    AND pg_get_indexdef(i.indexrelid) LIKE '%USING gin%search_vector%')
)
AND to_regclass('public.idx_facts_fts_next') IS NULL
AND to_regclass('public.idx_facts_fts_old') IS NULL
"""
PROJECTION = """
SELECT (SELECT value FROM public.config WHERE key='search.chunk_fts_state')='ready'
AND (SELECT value FROM public.config WHERE key='search.chunk_fts_version')='1'
AND EXISTS (
 SELECT FROM pg_index WHERE indexrelid='public.idx_chunks_search_vector'::regclass
 AND indrelid='public.content_chunks'::regclass AND indisvalid AND indisready AND indislive
)
AND EXISTS (
 SELECT FROM pg_constraint WHERE conrelid='public.chunk_fts'::regclass
 AND confrelid='public.content_chunks'::regclass AND contype='f'
 AND confdeltype='c' AND convalidated
)
AND 3 = (
 SELECT count(*) FROM pg_trigger WHERE tgenabled IN ('O','A') AND NOT tgisinternal
 AND ((tgrelid='public.pages'::regclass AND tgname='gbrain_chunk_fts_pages_routing_trg')
   OR (tgrelid='public.content_chunks'::regclass
       AND tgname IN ('gbrain_chunk_fts_chunks_ins_trg','gbrain_chunk_fts_chunks_upd_trg')))
)
AND EXISTS (
 SELECT FROM public.chunk_fts WHERE source_id='brain' AND slug='notes/flight-log'
)
AND NOT EXISTS (
 SELECT FROM (
   SELECT c.id, c.page_id, p.source_id, p.type, p.slug, c.chunk_source,
          c.modality, c.body_generation, c.search_vector
   FROM public.content_chunks c JOIN public.pages p ON p.id=c.page_id
   WHERE c.search_vector IS NOT NULL
 ) expected FULL JOIN public.chunk_fts actual ON actual.chunk_id=expected.id
 WHERE (expected.id, expected.page_id, expected.source_id, expected.type, expected.slug,
        expected.chunk_source, expected.modality, expected.body_generation, expected.search_vector)
 IS DISTINCT FROM
       (actual.chunk_id, actual.page_id, actual.source_id, actual.page_type, actual.slug,
        actual.chunk_source, actual.modality, actual.body_generation, actual.search_vector)
)
"""

NAMED_PROJECTION = PROJECTION.replace(
    "source_id='brain' AND slug='notes/flight-log'",
    "source_id='my-brain' AND slug='trial-before'",
)

# The fixture uses a BYPASSRLS role. The new tables should be private, and
# an upgrade alone must never enroll an existing source in episode collection.
EPISODES = """
WITH links(child, parent, action) AS (
 VALUES
 ('episode_enrollments','sources','r'),
 ('episode_source_cleanup_claims','sources','c'),
 ('episode_replay_seals','episode_enrollments','c'),
 ('episode_evidence','episode_enrollments','c')
)
SELECT 4 = (
 SELECT count(DISTINCT t.oid)
 FROM links l JOIN pg_class t ON t.relname=l.child AND t.relnamespace='public'::regnamespace
 JOIN pg_constraint c ON c.conrelid=t.oid AND c.contype='f' AND c.convalidated
 WHERE t.relkind='r' AND t.relrowsecurity
 AND c.confrelid=to_regclass('public.' || l.parent) AND c.confdeltype::text=l.action
 AND NOT EXISTS (
   SELECT FROM aclexplode(COALESCE(t.relacl, acldefault('r',t.relowner))) acl
   WHERE acl.grantee=0
 )
)
AND 8 = (
 SELECT count(*) FROM pg_index i JOIN pg_class idx ON idx.oid=i.indexrelid
 WHERE i.indisvalid AND i.indisready AND i.indislive AND (
  (i.indrelid='public.episode_evidence'::regclass AND idx.relname IN (
   'episode_evidence_snapshot','episode_evidence_expiry','episode_evidence_run',
   'episode_evidence_parent','episode_evidence_test','episode_evidence_tool','episode_evidence_skill'))
  OR (i.indrelid='public.episode_source_cleanup_claims'::regclass
     AND idx.relname='episode_source_cleanup_claims_expires_idx')
 )
)
AND NOT EXISTS (SELECT FROM public.episode_enrollments)
AND NOT EXISTS (SELECT FROM public.episode_source_cleanup_claims)
AND NOT EXISTS (SELECT FROM public.episode_replay_seals)
AND NOT EXISTS (SELECT FROM public.episode_evidence)
"""

# A replay must not infer an owner acknowledgment or create an intent.
ACKNOWLEDGMENTS = """
SELECT 3 = (
 SELECT count(*) FROM pg_attribute
 WHERE attrelid='public.write_gate_receipts'::regclass
 AND NOT attisdropped AND NOT attnotnull AND NOT atthasdef
 AND ((attname='acknowledged_at' AND atttypid='timestamptz'::regtype)
   OR (attname IN ('acknowledged_by','acknowledged_revision') AND atttypid='text'::regtype))
)
AND NOT EXISTS (
 SELECT FROM public.write_gate_receipts
 WHERE acknowledged_at IS NOT NULL OR acknowledged_by IS NOT NULL OR acknowledged_revision IS NOT NULL
)
"""
CONTINUITY = """
SELECT 3 = (
 SELECT count(*) FROM pg_class t
 WHERE t.relnamespace='public'::regnamespace AND t.relkind='r'
 AND t.relname IN ('tasks','task_corrections','action_intents')
 AND NOT EXISTS (
   SELECT FROM aclexplode(COALESCE(t.relacl, acldefault('r',t.relowner))) acl
   WHERE acl.grantee=0
 )
)
AND 2 = (
 SELECT count(DISTINCT conrelid) FROM pg_constraint
 WHERE conrelid IN ('public.task_corrections'::regclass,'public.action_intents'::regclass)
 AND contype='f' AND confrelid='public.tasks'::regclass AND confdeltype='c' AND convalidated
)
AND EXISTS (
 SELECT FROM pg_index WHERE indrelid='public.action_intents'::regclass
 AND indexrelid='public.idx_action_intents_active_effect_slot'::regclass
 AND indisvalid AND indisready AND indislive AND indisunique
 AND pg_get_indexdef(indexrelid) LIKE '%(owner_id, task_id, effect_slot)%'
 AND pg_get_expr(indpred, indrelid) LIKE '%approved%claiming%confirmed%uncertain_reconciling%'
)
AND NOT EXISTS (SELECT FROM public.tasks)
AND NOT EXISTS (SELECT FROM public.task_corrections)
AND NOT EXISTS (SELECT FROM public.action_intents)
"""
# v358 creates both partial indexes concurrently, outside the version transaction.
DERIVED_COVERAGE = """
SELECT 21 = (
 SELECT count(*) FROM pg_attribute
 WHERE attrelid='public.page_extraction_state'::regclass AND NOT attisdropped
 AND attname IN ('covered_revision','covered_extractable_hash','policy_hash','lineage_hash',
 'outcome','first_pending_at','last_attempted_revision','last_attempted_at','next_retry_at',
 'consecutive_failures','failure_budget_spent','last_error_code','authority_request_id',
 'write_policy','in_flight_attempt_id','in_flight_owner','in_flight_lease_expires_at',
 'dispatched_at','in_flight_idempotency_key','provider_batch_ref','watermark_updated_at')
)
AND 2 = (
 SELECT count(*) FROM pg_constraint
 WHERE conrelid='public.page_extraction_state'::regclass AND contype='c' AND convalidated
 AND ((conname='page_extraction_state_pipeline_check'
       AND pg_get_constraintdef(oid) LIKE '%facts_backstop%embeddings%dream_summary%')
   OR (conname='page_extraction_state_outcome_check'
       AND pg_get_constraintdef(oid) LIKE '%deferred%covered_populated%ambiguous_held%'))
)
AND 2 = (
 SELECT count(*) FROM pg_index
 WHERE indrelid='public.page_extraction_state'::regclass AND indisvalid AND indisready AND indislive
 AND ((indexrelid='public.page_extraction_state_due_idx'::regclass
       AND pg_get_indexdef(indexrelid) LIKE '%(pipeline, first_pending_at, last_attempted_at)%'
       AND pg_get_expr(indpred, indrelid) LIKE '%pending%deferred%failed%uncertain_reconciling%')
   OR (indexrelid='public.page_extraction_state_authority_req_idx'::regclass
       AND pg_get_indexdef(indexrelid) LIKE '%(authority_request_id)%'
       AND pg_get_expr(indpred, indrelid) LIKE '%authority_request_id IS NOT NULL%'))
)
AND EXISTS (SELECT FROM public.config WHERE key='derived.facts_durable_since_at'
            AND isfinite(value::timestamptz))
"""

# v359 may keep fp32 alone on a small populated library. Never require an
# optional halfvec build, but reject a missing or invalid advertised index.
VECTOR_INDEX = """
SELECT EXISTS (
 SELECT FROM pg_index WHERE indrelid='public.content_chunks'::regclass
 AND indexrelid=to_regclass('public.idx_chunks_embedding')
 AND indisvalid AND indisready AND indislive
)
AND NOT EXISTS (
 SELECT FROM pg_index WHERE indexrelid=to_regclass('public.idx_chunks_embedding_halfvec')
 AND NOT (indrelid='public.content_chunks'::regclass AND indisvalid AND indisready
 AND indislive AND pg_get_indexdef(indexrelid) LIKE '%halfvec_cosine_ops%')
)
AND (NOT EXISTS (SELECT FROM public.config
 WHERE key='search.vector_halfvec_state' AND value='ready')
 OR to_regclass('public.idx_chunks_embedding_halfvec') IS NOT NULL)
"""
LIBRARIES = """
SELECT NOT EXISTS (SELECT library_id, access_epoch, disconnect_epoch FROM public.libraries)
AND NOT EXISTS (SELECT library_id, principal, revoked_at FROM public.library_grants)
AND NOT EXISTS (SELECT session_id, library_slug FROM public.library_session_taint)
AND 3 = (SELECT count(*) FROM pg_index WHERE indisvalid AND indisready AND indislive
 AND indexrelid IN ('public.idx_libraries_status'::regclass,
 'public.idx_library_grants_principal_active'::regclass,
 'public.idx_library_session_taint_slug'::regclass))
"""
CLOSING_MARKS = """
SELECT EXISTS (SELECT FROM pg_trigger
 WHERE tgrelid='public.access_pending_coverage'::regclass
 AND tgname='access_pending_coverage_keep_closing_marks'
 AND tgfoid='public.gbrain_access_keep_closing_marks()'::regprocedure
 AND NOT tgisinternal AND tgenabled IN ('O','A') AND tgtype=31)
"""
KEPT_PAGES = """
SELECT NOT EXISTS (SELECT source_id, slug, page_id, closed, limited, restored_at FROM public.kept_pages)
AND NOT EXISTS (SELECT kept_id, tbl, data FROM public.kept_page_rows)
AND 3 = (SELECT count(*) FROM pg_index WHERE indisvalid AND indisready AND indislive
 AND indexrelid IN ('public.idx_kept_pages_slug'::regclass, 'public.idx_kept_pages_page'::regclass,
 'public.idx_kept_page_rows_kept'::regclass))
"""


# A cold copy of a cleanly stopped generated predecessor is the rollback
# source. Never start the old image on a database touched by its successor.
# The one reviewed UID change is confined to a second, offline copy of PGDATA.
SPLIT = ("/data/postgres", "/var/lib/gbrain", "/config/caddy", "/my-brain")
COLD_COPY = r"""
import hashlib, os, stat, subprocess, sys
from pathlib import Path

def require(ok):
    if not ok:
        raise ValueError("Unexpected cold-copy contents, permissions or owners")

def inventory(root):
    entries = {}
    def fail(error):
        raise error
    require(root.is_dir() and not root.is_symlink())
    for directory, dirs, files in os.walk(root, onerror=fail):
        for path in [Path(directory), *(Path(directory)/p for p in dirs + files)]:
            info = path.lstat()
            require(info.st_dev == root.stat().st_dev)
            mode = stat.S_IMODE(info.st_mode)
            digest = "directory"
            if not stat.S_ISDIR(info.st_mode):
                require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and mode & 0o7000 == 0)
                with path.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
            entries[path.relative_to(root)] = (digest, mode, info.st_uid, info.st_gid)
    return entries

def copy(src, dst, operation, pg=Path("data/postgres")):
    original = inventory(src)
    require(not src.samefile(dst))
    if pg == Path(".") or operation == "prepare":
        require(pg in original)
    if pg in original:
        require((src / pg / "PG_VERSION").read_text().strip() == "17")
        require(pg / "postmaster.pid" not in original)
        require(not any((src / pg / "pg_tblspc").iterdir()))
        require((src / pg / "pg_wal").is_dir())
    if operation != "compare":
        require(not any(dst.iterdir()))
        subprocess.run(["cp", "-a", "--", str(src) + "/.", str(dst) + "/"], check=True)
    require(inventory(dst) == original)
    expected = original.copy()
    if operation == "prepare":
        require(pg in original)
        cluster = [path for path in original if path.is_relative_to(pg)]
        require(all(original[p][2:] == (100,102) for p in cluster))
        for p in cluster:
            os.chown(dst / p, 997, 997, follow_symlinks=False)
            expected[p] = (*original[p][:2],997,997)
    require(inventory(dst) == expected and inventory(src) == original)

operation = sys.argv[1]
require(operation in ("copy", "compare", "prepare"))
ordinary = "compare" if operation == "compare" else "copy"
copy(Path("/origin-brain"), Path("/copy-brain"), ordinary, None)
if sys.argv[2:] == ["split"]:
    copy(Path("/origin-home"), Path("/copy-home"), ordinary, None)
    copy(Path("/origin-caddy"), Path("/copy-caddy"), ordinary, None)
    copy(Path("/origin-pg"), Path("/copy-pg"), operation, Path("."))
else:
    require(len(sys.argv) == 2)
    copy(Path("/origin-app"), Path("/copy-app"), operation)
"""


def cold_copy(config, original, target, operation="copy"):
    split = set(original) == set(SPLIT)
    keys = SPLIT if split else MOUNTS[GBRAIN]
    labels = ("pg", "home", "caddy", "brain") if split else ("app", "brain")
    ids = [*original.values(), *target.values()]
    require(
        set(original) == set(target) == set(keys)
        and len(set(ids)) == 2 * len(keys)
        and all(re.fullmatch("[a-f0-9]{64}", v) for v in ids)
        and re.fullmatch("sha256:[0-9a-f]{64}", config)
        and operation in ("copy", "compare", "prepare"),
        "Expected distinct generated volumes and pinned recovery image",
    )
    flags = []
    for path, label in zip(keys, labels, strict=True):
        flags += ["-v", original[path] + ":/origin-" + label + ":ro"]
        flags += [
            "--mount",
            f"type=volume,src={target[path]},dst=/copy-{label},volume-nocopy",
        ]
    docker(
        "run",
        "--rm",
        "--network",
        "none",
        "--entrypoint",
        "python3",
        *flags,
        config,
        "-IB",
        "-c",
        COLD_COPY,
        operation,
        *(["split"] if split else []),
        timeout=600,
    )


def require_accounts(old, candidate):
    owners = [
        docker(
            "run",
            "--rm",
            "--network",
            "none",
            "--entrypoint",
            "sh",
            config,
            "-ec",
            'printf "%s:%s" "$(id -u postgres)" "$(id -g postgres)"',
        )
        for config in (old, candidate)
    ]
    require(owners == ["100:102", "997:997"], "Unreviewed PostgreSQL account mapping")


def prepare_history(old, candidate, schema, original, branch, env):
    if schema != 294:
        require(schema in (331, 343, 358, 362), "Unreviewed predecessor")
        cold_copy(candidate, original, branch)
        return
    require_accounts(old, candidate)
    with ExitStack() as stack:
        blocked = volumes(stack, MOUNTS[GBRAIN])
        cold_copy(candidate, original, blocked)
        with boot(GBRAIN, candidate, blocked, env, pause=True) as cid:
            refusal(cid, "Check existing database and home ownership")
        cold_copy(candidate, original, blocked, "compare")
    # The explicitly assisted fixture uses a different empty set of volumes.
    cold_copy(candidate, original, branch, "prepare")
    print(
        "Verified blocked direct 294 boot, unchanged copy and assisted PG-only preparation",
        flush=True,
    )


def instrument_writer(old, data, start):
    """Instrument only a disposable PG copy. Never start a relocated writer."""
    require(
        re.fullmatch("sha256:[0-9a-f]{64}", old) and re.fullmatch("[0-9a-f]{64}", data),
        "Expected disposable writer copy",
    )
    result = docker(
        "run",
        "--rm",
        "-i",
        "--network",
        "none",
        "--cpus",
        "2",
        "--memory",
        "3g",
        "--memory-swap",
        "3g",
        "-v",
        data + ":/data/aio",
        "--entrypoint",
        "gosu",
        old,
        "postgres",
        "sh",
        "-ec",
        """
        export PGDATA=/data/aio/data/postgres
        ctl=/usr/lib/postgresql/17/bin/pg_ctl
        test "$(cat "$PGDATA/PG_VERSION")" = 17
        "$ctl" -s -w -l /tmp/fixture.log -o "-c listen_addresses= -k /tmp" start
        trap '"$ctl" -s -w -m fast stop' EXIT
        psql -XAtq -h /tmp -v ON_ERROR_STOP=1 -d gbrain
        """,
        stdin=VERSION + ";\n" + INSTRUMENT + ";\n",
    )
    require(result == str(start), "Wrong writer recovery point")


def archive_interruptions(old, candidate, target, original, env, *, start=OLD):
    """Each interruption starts from a new stopped copy of its predecessor."""
    require(
        type(target) is int
        and type(start) is int
        and (
            (start == OLD and target in (OLD, *TARGETS))
            or (start, target) in {(358, 362), (358, 364), (362, 364)}
        ),
        "Unreviewed archive schema",
    )
    if target == OLD:
        print(
            "Manual image and archive both use schema 343. No schema migration.",
            flush=True,
        )
        return
    for revision in range(start + 1, target + 1):
        with ExitStack() as stack:
            failed = volumes(stack, MOUNTS[GBRAIN])
            cold_copy(candidate, original, failed)
            if start in (358, 362):
                instrument_writer(old, failed["/data/aio"], start)
            else:
                with boot(GBRAIN, old, failed, env) as cid:
                    require(
                        query(cid, VERSION, "gbrain") == str(OLD),
                        "Wrong clean recovery point",
                    )
                    query(cid, INSTRUMENT, "gbrain")
            with boot(
                GBRAIN, candidate, failed, env, extra=marker(revision), pause=True
            ) as cid:
                stop_at(cid, revision)
            with boot(GBRAIN, candidate, failed, env, pause=True) as cid:
                refusal(
                    cid,
                    "Unfinished schema migration. Restore a verified recovery copy before restarting.",
                )
                hold = "/data/aio/gbrain-home/.gbrain/aio-migration.json"
                docker("exec", cid, "test", "!", "-L", hold)
                require(
                    json.loads(docker("exec", cid, "cat", hold))
                    == {"from": start, "to": target}
                    and query(cid, VERSION, "gbrain") == str(revision - 1),
                    "Failed migration advanced or lost its hold",
                )
            print(
                "Verified durable migration hold after interrupted version",
                revision,
                flush=True,
            )


def history_inputs(old, candidate, ids):
    require(
        os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
        and not os.getenv("DOCKER_HOST")
        and not os.getenv("DOCKER_CONTEXT")
        and all(re.fullmatch("sha256:[a-f0-9]{64}", v) for v in (old, candidate))
        and old != candidate
        and all(re.fullmatch("[a-f0-9]{64}", v) for v in ids)
        and len(set(ids)) == len(ids),
        "Expected disposable recovery inputs",
    )
    original = dict(zip(MOUNTS[GBRAIN], ids[:2], strict=True))
    env = Brain().env
    for key in ("POSTGRES_PASSWORD", "GBRAIN_ADMIN_BOOTSTRAP_TOKEN"):
        env[key] = os.environ[key]
    return original, env


def prepare_arm607(old, candidate, schema, *ids):
    """Only the old ARM64 storage copy. Its historical proxy cannot serve TLS."""
    require(
        platform.machine() == "aarch64" and schema == "294" and len(ids) == 4,
        "Expected native ARM64 .607 recovery",
    )
    original, env = history_inputs(old, candidate, ids)
    branch = dict(zip(MOUNTS[GBRAIN], ids[2:], strict=True))
    prepare_history(old, candidate, 294, original, branch, env)


def archive_history(action, old, candidate, schema, *ids):
    starts = {"interrupt": OLD, "interrupt-358": 358, "interrupt-362": 362}
    interrupt = action in starts
    require(
        platform.machine() == "x86_64"
        and (interrupt or action in ("prepare", "restore"))
        and len(ids) == (2 if interrupt else 4),
        "Expected a disposable native AMD64 recovery trial",
    )
    original, env = history_inputs(old, candidate, ids)
    if interrupt:
        start = starts[action]
        archive_interruptions(old, candidate, int(schema), original, env, start=start)
        return
    branch = dict(zip(MOUNTS[GBRAIN], ids[2:], strict=True))
    if action == "restore":
        cold_copy(candidate, original, branch)
    else:
        prepare_history(old, candidate, int(schema), original, branch, env)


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


def verify(cid, version, *, named=False):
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
    require(clock == ("t" if version >= 351 else "f"), "Unexpected publication clock")
    if version >= 354:
        require(query(cid, SEARCH_INDEXES, "gbrain") == "3", "Invalid search indexes")
        projection = NAMED_PROJECTION if named else PROJECTION
        require(query(cid, projection, "gbrain") == "t", "Incomplete chunk projection")
        projection_preview(cid)
    else:
        require(
            query(cid, "SELECT to_regclass('public.chunk_fts') IS NULL", "gbrain")
            == "t",
            "Unexpected chunk projection",
        )
    if version >= 355:
        require(
            query(cid, EPISODES, "gbrain") == "t",
            "Unexpected episode schema or enrollment",
        )

    if version >= 358:
        for sql, name in (
            (ACKNOWLEDGMENTS, "receipt acknowledgments"),
            (CONTINUITY, "continuity ledger"),
            (DERIVED_COVERAGE, "derived coverage"),
        ):
            require(query(cid, sql, "gbrain") == "t", f"Unexpected {name}")

    if version >= 362:
        for sql, name in (
            (VECTOR_INDEX, "vector indexes"),
            (LIBRARIES, "libraries"),
            (CLOSING_MARKS, "closing marks"),
            (KEPT_PAGES, "kept pages"),
        ):
            require(query(cid, sql, "gbrain") == "t", f"Unexpected {name}")

    if version == 364:
        verify_lookup_indexes(cid)


# The native PG17 fixtures use UTF8. Require the v363 person lookup and all
# three v364 indexes, including readiness after a concurrent index build.
LOOKUP_INDEXES = """
SELECT count(*) = 4 AND current_setting('server_encoding') = 'UTF8'
FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid
JOIN pg_am a ON a.oid=c.relam
WHERE i.indisvalid AND i.indisready AND i.indislive
AND c.relnamespace='public'::regnamespace
AND (c.relname, i.indrelid, a.amname, i.indnkeyatts, i.indpred IS NOT NULL,
     i.indexprs IS NOT NULL) IN (
  ('idx_pages_person_keys', 'public.pages'::regclass, 'gin', 1, true, true),
  ('idx_fact_withdrawals_hash', 'public.fact_withdrawals'::regclass, 'btree', 4, false, false),
  ('idx_content_chunks_claim_key', 'public.content_chunks'::regclass, 'btree', 2, false, true),
  ('idx_pages_facts_fence', 'public.pages'::regclass, 'btree', 2, true, false)
)
"""


def verify_lookup_indexes(cid):
    require(query(cid, LOOKUP_INDEXES, "gbrain") == "t", "Unexpected lookup indexes")


def projection_preview(cid):
    preview = json.loads(gcli(cid, "repair", "chunk-fts", "--dry-run", "--json"))
    status = preview["status"]
    require(
        preview["kind"] == "chunk-fts"
        and preview["mode"] == "preview"
        and preview["needs_apply"] is False
        and status["state"] == "ready"
        and status["indexValid"] is True
        and status["selectable"] is True
        and (not status["rlsActive"] or status["rlsReadable"] is True)
        and isinstance(status["sampledDrift"], dict)
        and status["sampledDrift"].get("total") == 0,
        "Native keyword projection check failed",
    )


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
    stage_identity(cid, point)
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
    identity = seed_brain(old, data)
    with boot(GBRAIN, old, {**data, **staging}, env) as cid:
        wait_for_snapshot_source(cid, identity)
        case.seed(cid)
        verify(cid, OLD)
        vector = vector_identity(cid, seed=True)
        wait_for_snapshot_storage(cid)
        point = snapshot(cid)
    for target in (branch, rollback):
        copy_restore(old, GBRAIN, point, staging["/restore"], target)
    with boot(GBRAIN, old, branch, env) as cid:
        verify(cid, OLD)
        require(vector_identity(cid) == vector, "Pre-upgrade pgvector changed")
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
            require(vector_identity(cid) == vector, "Installed pgvector changed")
            case.check(cid)
            case.edit(cid)
            if version >= 351:
                page = publication_clock(cid)
        with boot(GBRAIN, config, paths, env) as cid:
            verify(cid, version)
            require(vector_identity(cid) == vector, "Recreated pgvector changed")
            case.check(cid, True)
            if version >= 351:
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
        require(vector_identity(cid) == vector, "Original pgvector changed")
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
