"""Replay the historical split /my-brain graph hold on new disposable volumes."""

import hashlib
import json
import os
import platform
import re
import secrets
import sys
import time
from contextlib import ExitStack
from pathlib import Path

from gbrain_config import (
    QUIET_SQL,
    client,
    connect,
    edit_known_page,
    seed_pages,
    verify_runtime,
    writer_snapshot,
)
from migration_replay import (
    boot,
    certificate,
    private_digest,
    query,
    saved_client,
    wait_for_saved_source,
)
from schema_replay import SPLIT, VERSION, cold_copy, require_accounts
from stateful import GBRAIN, ORIGIN, Brain, docker, gcli, request, require, volumes

PUBLISHED_890 = (
    "sha256:7c20b6b0b8477a16c44f868dd83026053351cf3698a4e625a10630b4bb7b62c1"
)
PRIOR = "sha256:a441ee882e1bfc62f9e749c4150cfa97ec6fb7dfd1baab367f6b984a05319c8b"
PG, HOME, _, _ = SPLIT
CERT = certificate(SPLIT)
LEGACY_SYNC = """
SELECT EXISTS (SELECT FROM public.minion_jobs
  WHERE name='sync' AND status='dead' AND data->>'sourceId'='brain'
    AND idempotency_key='first-boot-sync:brain')
AND NOT EXISTS (SELECT FROM public.minion_jobs
  WHERE status NOT IN ('completed','failed','cancelled','dead')
  AND NOT (name='facts-absorb' AND status='delayed'))
"""
# Preserve the actual broken historical receipt and require a terminal job.
# A graph marker alone is never authority to start clients.
GRAPH = r"""
cd /var/lib/gbrain/.gbrain
for f in need-first-sync need-first-doctor graph-backfill.done aio-setup.json; do
    test ! -e "$f" && test ! -L "$f" || exit 1
done
for f in need-graph-backfill first-sync.enqueued first-doctor.done first-sync.job; do
    test -f "$f" && test ! -L "$f" || exit 1
done
printf '}\n' | cmp - first-sync.job
test -z "$(find /my-brain -mindepth 1 ! -path /my-brain/history.md -print -quit)"
sha256sum config.json need-graph-backfill first-sync.enqueued first-doctor.done \
    first-sync.job /my-brain/history.md /config/caddy/certs/{cert,key,ca}.pem
stat -c '%u:%g:%a' /my-brain /my-brain/history.md need-graph-backfill
"""


def settled(cid):
    quiet = False
    for _ in range(75):
        doctor = docker(
            "exec",
            cid,
            "sh",
            "-ec",
            "cd /var/lib/gbrain/.gbrain && if test -f first-doctor.done && test -f first-sync.enqueued; then echo done; fi",
        )
        ready = (
            doctor == "done"
            and query(cid, LEGACY_SYNC, "gbrain") == "t"
            and query(cid, QUIET_SQL, "gbrain") == "t"
        )
        if ready and quiet:
            return
        quiet = ready
        time.sleep(2)
    raise RuntimeError(
        "Historical sync or native effects did not reach a terminal state"
    )


def identity(cid):
    return (
        docker("exec", cid, "bash", "-ec", GRAPH),
        query(
            cid,
            """SELECT id,local_path,config->>'federated',archived
                      FROM public.sources ORDER BY id;
                     SELECT key,value FROM public.config WHERE key='sources.default'""",
            "gbrain",
        ),
        query(
            cid,
            """SELECT client_id,client_secret_hash,scope,source_id,federated_read,
                     grant_types,token_endpoint_auth_method,deleted_at
                     FROM public.oauth_clients WHERE client_name IN ('history-reader','config-check') ORDER BY client_id""",
            "gbrain",
        ),
    )


def read_client(cid, grant):
    call = connect(cid, grant, read_only=True, cert=CERT)
    require(
        not call(3, "list_pages", source_id="default", limit=1).get("isError"),
        "Historical default client could not read",
    )


def verify_graph(cid, before, grant, *, copied):
    verify_runtime(cid, HOME)
    require(
        identity(cid) == before, "Split source, document, grant or graph state changed"
    )
    docker(
        "exec",
        cid,
        "sh",
        "-ec",
        """
        cd /run/gbrain-aio
        for path in ready source path scheduled verified /source/.gbrain-owner-*.json; do
            test ! -e "$path" && test ! -L "$path" || exit 1
        done
        if test "$1" = copied; then
            test -f awaiting-import && test ! -e /run/gbrain-aio-clients-ready
        else
            test ! -e awaiting-import && test -f /run/gbrain-aio-clients-ready
        fi
        """,
        "_",
        "copied" if copied else "original",
    )
    status = json.loads(docker("exec", cid, "cat", HOME + "/.gbrain/aio-status.json"))
    if copied:
        require(
            status == {"state": "legacy_import_pending"}, "Copied writer was not fenced"
        )
        for url in ("/mcp", "/token"):
            require(
                request(cid, ORIGIN + url, {}, cert=CERT)[0] == 503,
                "Copied writer exposed clients",
            )
    else:
        require(
            status == {"state": "unregistered_mount", "graph_pending": True},
            "Missing original graph hold",
        )
        read_client(cid, grant)


def edit_default(cid, writer, phase):
    root = query(
        cid, "SELECT local_path FROM public.sources WHERE id='default'", "gbrain"
    )
    require(
        re.fullmatch(HOME + r"/\.gbrain/content/[0-9a-f-]{36}/default", root),
        "Unexpected internal source",
    )
    call = connect(cid, writer, cert=CERT)
    previous = set()
    edit = None

    def observe(n, op, **params):
        nonlocal edit
        # Capture the actual edit, not the initial creation or later stale retry.
        if op == "put_page" and "expected_revision" in params and edit is None:
            edit = (params["request_id"], params["slug"], writer[0])
            previous.update(
                query(cid, "SELECT id FROM public.minion_jobs", "gbrain").splitlines()
            )
        return call(n, op, **params)

    edit_known_page(cid, observe, phase, "default", root)
    require(edit, "Missing revision-guarded MCP edit")
    # The job refers to the internal row ID. Match the caller's UUID separately.
    sql = """
        SELECT j.id, r.request_id, r.slug, r.principal_id FROM public.minion_jobs j
        JOIN public.persistence_requests r ON CAST(r.id AS text)=j.data->>'persistence_request_id'
        JOIN public.sources s ON s.id=r.source_id AND s.incarnation=r.source_incarnation
        WHERE j.name='facts-absorb' AND j.status IN ('delayed','waiting')
          AND j.queue='default' AND j.data->>'sourceId'='default'
          AND j.data->>'source'='mcp:put_page' AND j.data->>'slug'=r.slug
          AND j.idempotency_key='facts-absorb:write:' || CAST(r.id AS text)
          AND r.operation='put_page' AND r.principal_kind='oauth_client'
          AND r.state='committed' AND r.recovery IS NULL AND r.source_id='default'
    """
    for _ in range(30):
        for row in query(cid, sql, "gbrain").splitlines():
            job, request_id, slug, principal = row.split("|")
            if job not in previous and (request_id, slug, principal) == edit:
                return
        time.sleep(1)
    raise RuntimeError("Missing new fact job for the committed MCP edit")


def saved_split(old, candidate, env, schema, target):
    """These releases created a registered default writer, not a legacy graph job."""
    with ExitStack() as stack:
        alias = volumes(stack, SPLIT)
        normal = dict(alias)
        normal["/source/brain"] = normal.pop("/my-brain")
        with boot(GBRAIN, old, normal, {**env, "EMBEDDING_MODEL": "none"}) as cid:
            wait_for_saved_source(cid, normal)
            verify_runtime(cid, HOME)
            require(
                query(cid, VERSION, "gbrain") == str(schema), "Wrong saved predecessor"
            )
            cert = docker("exec", cid, "sha256sum", CERT)
            seed_pages(cid, HOME)
            keys = client(cid)
            digest = private_digest(cid, normal)
            saved_client(cid, keys, normal, "before", digest)
            for _ in range(40):
                if query(cid, QUIET_SQL, "gbrain") == "t":
                    time.sleep(2)
                    if query(cid, QUIET_SQL, "gbrain") == "t":
                        break
                time.sleep(2)
            else:
                raise RuntimeError("Saved source has unfinished writes")
        # A changed path must fence writes twice. Return to the real path
        # before exercising both original-client edits on the new image.
        for paths, phase in (
            (alias, "after"),
            (alias, "again"),
            (normal, "after"),
            (normal, "again"),
        ):
            with boot(GBRAIN, candidate, paths, env) as cid:
                verify_runtime(cid, HOME)
                require(
                    query(cid, VERSION, "gbrain") == str(target)
                    and query(cid, "SHOW data_directory", "gbrain") == PG
                    and docker("exec", cid, "sha256sum", CERT) == cert,
                    "Wrong saved cluster, schema or certificate",
                )
                saved_client(cid, keys, paths, phase, digest)
    print(
        f"Verified split saved writer, fenced alias and recreation {schema}", flush=True
    )


def writer_state(name, state):
    doc = writer_snapshot(name, "default")
    (item,) = doc["bindings"]
    require(
        doc["enabled"] is True
        and doc["local_host_id"]
        and item["worktree_id"]
        and item["state"] == state
        and item["source_id"] == "default"
        and item["local_path"] == "/source/brain"
        and item["owner_host_id"] == doc["local_host_id"]
        and not doc["admin_lock"]["locked"]
        and re.fullmatch("[a-f0-9]{64}", doc["admin_state"])
        and re.fullmatch("[0-9]+", str(item["owner_epoch"])),
        "Unexpected default writer",
    )
    return doc, item


def relocate_default(name):
    """Explicit native self-transfer on a fenced, disposable registered copy only."""

    def transfer(*args):
        return json.loads(gcli(name, "sources", "writer", "transfer", *args, "--json"))

    records = """
        set -- /source/.gbrain-owner-*.json
        dest=/data/aio/gbrain-home/.gbrain/persistence/source-parent-reservation.json
        test "$#" = 1 || exit 1
        for f in "$1" "$dest"; do
          test -f "$f" && test ! -L "$f" && test "$(stat -c '%u:%g:%a:%h' "$f")" = 99:100:600:1 || exit 1
        done
    """
    doc, old = writer_state(name, "active")
    require(
        [
            r["state"]
            for r in doc["onboarding"]["sources"]
            if r["source_id"] == "default"
        ]
        == ["recovery_required"],
        "Expected a fenced copy",
    )
    docker(
        "exec",
        name,
        "sh",
        "-ec",
        records
        + """
        cmp -s "$1" "$dest" || exit 1
        for flag in ready scheduled verified;do test ! -e "/run/gbrain-aio/$flag" || exit 1;done
    """,
    )
    flags = ("default", "--self-transfer", "--confirm-relocated-root")
    preview = transfer("prepare", *flags, "--dry-run")
    require(preview["relocated"] is True, "Missing relocation preview")
    plan = transfer(
        "prepare",
        *flags,
        "--admin-intent",
        "writer_transfer_prepare",
        "--expected-state",
        doc["admin_state"],
    )
    mid, current = writer_state(name, "draining")
    digest = plan["manifest"]["digest"]
    epoch = str(plan["owner_epoch"])
    require(
        plan["prepared"] is True
        and plan["source_id"] == "default"
        and not plan.get("untracked_files", 0)
        and old["worktree_id"] == plan["worktree_id"] == current["worktree_id"]
        and str(old["owner_epoch"]) == epoch == str(current["owner_epoch"])
        and re.fullmatch("[a-f0-9]{64}", digest)
        and preview["manifest"]["digest"] == digest == current["manifest_digest"],
        "Wrong transfer manifest",
    )
    accept = (
        "accept",
        *flags,
        "--path",
        "/source/brain",
        "--expected-epoch",
        epoch,
        "--manifest",
        digest,
    )
    require(
        transfer(*accept, "--dry-run")["manifest_matches"] is True,
        "Wrong relocation preview",
    )
    result = transfer(
        *accept,
        "--admin-intent",
        "writer_transfer_accept",
        "--expected-state",
        mid["admin_state"],
    )
    _, active = writer_state(name, "active")
    require(
        result["transferred"] is True
        and old["worktree_id"] == active["worktree_id"]
        and int(active["owner_epoch"]) == int(epoch) + 1,
        "Writer transfer failed",
    )
    # Preserve only the exact newly issued native parent bytes, as in stateful.py.
    docker(
        "exec",
        name,
        "gosu",
        "gbrain",
        "sh",
        "-ec",
        records + 'install -m 600 "$1" "$dest" && cmp -s "$1" "$dest"',
    )


def check_writer(name, phase, old, candidate):
    archive(candidate, old)
    require(
        old in (PRIOR, PUBLISHED_890)
        and re.fullmatch("history-[0-9a-f]{20}", name)
        and phase in ("seed", "direct", "relocate", "restored")
        and docker("inspect", "-f", "{{.Image}} {{.HostConfig.NetworkMode}}", name)
        == (candidate if phase == "direct" else old) + " none",
        "Unexpected history container",
    )
    if phase == "relocate":
        relocate_default(name)
    doc, binding = writer_state(name, "active")
    if phase != "relocate":
        require(
            [
                r["state"]
                for r in doc["onboarding"]["sources"]
                if r["source_id"] == "default"
            ]
            == ["ready"],
            "Writer not ready",
        )
    records = docker(
        "exec",
        name,
        "sh",
        "-ec",
        """
        set -- /source/.gbrain-owner-*.json
        dest=/data/aio/gbrain-home/.gbrain/persistence/source-parent-reservation.json
        test "$#" = 1 && test -s "$1" && test ! -L "$1" && cmp -s "$1" "$dest" || exit 1
        sha256sum "$dest" /source/brain/.gbrain-owner.json
        """,
    )
    value = [
        doc["brain_id"],
        binding["source_incarnation"],
        binding["worktree_id"],
        binding["owner_host_id"],
    ]
    print(
        hashlib.sha256(json.dumps(value).encode()).hexdigest()
        + ":"
        + hashlib.sha256(records.encode()).hexdigest()
        + ":"
        + str(binding["owner_epoch"])
    )


def split_trial(old, candidate, schema):
    require(
        type(schema) is int
        and (
            schema in (294, 331, 343)
            or (schema == 358 and old == PRIOR)
            or (schema == 362 and old == PUBLISHED_890)
        )
        and old != candidate
        and all(re.fullmatch("sha256:[a-f0-9]{64}", v) for v in (old, candidate)),
        "Wrong split fixture",
    )
    if schema == 294:
        require_accounts(old, candidate)
    env = {**Brain().env, "POSTGRES_PASSWORD": secrets.token_hex(24)}
    del env["AIO_APPDATA"]
    if schema in (358, 362):
        target = os.getenv("WRITER_TARGET")
        require(
            (schema, target) in {(358, "362"), (358, "364"), (362, "364")},
            "Unreviewed split destination",
        )
        return saved_split(old, candidate, env, schema, target)
    started = time.monotonic()
    with ExitStack() as stack:
        original, branch, clone = [volumes(stack, SPLIT) for _ in range(3)]
        require(
            len({*original.values(), *branch.values(), *clone.values()}) == 12,
            "Overlapping split volumes",
        )
        with boot(GBRAIN, old, original, env) as cid:
            require(
                query(cid, VERSION, "gbrain") == str(schema),
                "Unexpected historical schema",
            )
            docker(
                "exec",
                cid,
                "sh",
                "-ec",
                "umask 022; set -C; echo original >/my-brain/history.md",
            )
            grant = client(cid, read_only=True)
            writer = client(cid)
            read_client(cid, grant)
            settled(cid)
            before = identity(cid)
        # Require the same PG accounts as the consolidated trial. On
        # 294 only, prepare the stopped PG copies. Never chown the original.
        operation = "prepare" if schema == 294 else "copy"
        cold_copy(candidate, original, branch, operation)
        cold_copy(candidate, original, clone, operation)
        # The old PG volume and identical offline copies of the other three
        # roots remain an independent recovery point until the last boot.
        recovery = {**branch, PG: original[PG]}
        active = {**original, PG: branch[PG]}
        with boot(GBRAIN, candidate, clone, env) as cid:
            verify_graph(cid, before, grant, copied=True)
        for phase in ("before", "after"):
            with boot(GBRAIN, candidate, active, env) as cid:
                verify_graph(cid, before, grant, copied=False)
                edit_default(cid, writer, phase)
        with boot(GBRAIN, old, recovery, env) as cid:
            require(
                query(cid, VERSION, "gbrain") == str(schema)
                and identity(cid) == before,
                "Split cold recovery changed",
            )
            read_client(cid, grant)
    print(
        "Verified original and fenced split writers, grant and separate cold recovery",
        schema,
        round(time.monotonic() - started),
        "seconds",
        flush=True,
    )


def archive(candidate, old):
    require(
        os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
        and not os.getenv("DOCKER_HOST")
        and not os.getenv("DOCKER_CONTEXT")
        and platform.machine() == "x86_64"
        and os.getenv("APP") == GBRAIN,
        "Expected a disposable native hosted job",
    )
    facts = json.loads(Path("candidate.json").read_bytes())
    require(
        facts["app"] == GBRAIN
        and facts["platform"] == "linux/amd64"
        and facts["config"] == candidate
        and re.fullmatch("[a-f0-9]{40}", facts["revision"]),
        "Split trial differs from verified archive",
    )
    require(old != candidate, "Expected distinct historical image")


def main(old, candidate, schema):
    archive(candidate, old)
    split_trial(old, candidate, int(schema))


if __name__ == "__main__":
    main(*sys.argv[1:])
