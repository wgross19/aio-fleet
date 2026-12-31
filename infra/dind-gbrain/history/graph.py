gates = {
    "grants": "\n    SELECT EXISTS (SELECT FROM public.oauth_clients\n      WHERE source_id=:'target' AND source_grant IS NULL\n        AND federated_read=ARRAY[:'target']::text[]\n        AND deleted_at IS NULL AND nullif(client_secret_hash, '') IS NOT NULL\n        AND 'client_credentials'=ANY(grant_types)\n        AND 'read'=ANY(string_to_array(scope, ' '))\n        AND (coalesce(client_secret_expires_at,0)=0\n             OR client_secret_expires_at>extract(epoch FROM now())))\n",
    "completed": "\n    SELECT EXISTS (SELECT FROM public.oauth_clients\n      WHERE source_id=:'target' AND source_grant IS NULL\n        AND federated_read=ARRAY[:'target']::text[]\n        AND deleted_at IS NULL AND nullif(client_secret_hash, '') IS NOT NULL\n        AND 'client_credentials'=ANY(grant_types)\n        AND 'read'=ANY(string_to_array(scope, ' '))\n        AND (coalesce(client_secret_expires_at,0)=0\n             OR client_secret_expires_at>extract(epoch FROM now())))\n\n    AND (SELECT count(*)=1 AND bool_and(name='sync' AND status='completed'\n         AND data->>'sourceId'=:'target') IS TRUE FROM public.minion_jobs\n         WHERE idempotency_key='first-boot-sync:' || :'target')\n    AND EXISTS (SELECT FROM public.pages WHERE source_id=:'target'\n        AND deleted_at IS NULL AND nullif(source_path,'') IS NOT NULL)\n    AND EXISTS (SELECT FROM public.sources WHERE id=:'target'\n        AND last_commit ~ '^[0-9a-f]{40}$' AND local_path=:'mount')\n    AND NOT EXISTS (SELECT FROM public.sources s\n        WHERE s.archived IS NOT FALSE OR s.config->>'mirror_read_only'='true'\n        OR (s.local_path IS NOT NULL AND NOT EXISTS (\n            SELECT FROM public.persistence_source_bindings b\n            JOIN public.persistence_worktrees w ON w.id=b.worktree_id\n            JOIN public.persistence_host_bindings h\n              ON h.worktree_id=w.id AND h.host_id=w.owner_host_id\n            WHERE b.source_id=s.id AND b.source_incarnation=s.incarnation\n              AND w.state='active' AND w.owner_host_id=:'owner'\n              AND h.local_path=s.local_path)))\n    AND NOT EXISTS (SELECT FROM public.config c WHERE c.key='sources.default'\n        AND c.value<>'' AND NOT EXISTS (\n            SELECT FROM public.sources s WHERE s.id=c.value AND NOT s.archived))\n",
    "jobs": "\n    SELECT EXISTS (SELECT FROM public.oauth_clients\n      WHERE source_id=:'target' AND source_grant IS NULL\n        AND federated_read=ARRAY[:'target']::text[]\n        AND deleted_at IS NULL AND nullif(client_secret_hash, '') IS NOT NULL\n        AND 'client_credentials'=ANY(grant_types)\n        AND 'read'=ANY(string_to_array(scope, ' '))\n        AND (coalesce(client_secret_expires_at,0)=0\n             OR client_secret_expires_at>extract(epoch FROM now())))\n\n    AND NOT EXISTS (SELECT FROM public.minion_jobs j\n      WHERE j.status NOT IN ('completed','failed','cancelled','dead')\n        AND (j.name='facts-absorb' AND j.status IN ('delayed','waiting')\n          AND j.queue='default' AND j.data->>'source'='mcp:put_page'\n          AND EXISTS (\n            SELECT FROM public.persistence_requests r\n            JOIN public.sources s ON s.id=r.source_id AND s.incarnation=r.source_incarnation\n            JOIN public.persistence_source_bindings b ON b.source_id=s.id\n              AND b.source_incarnation=s.incarnation AND b.worktree_id=r.worktree_id\n            WHERE r.id=(j.data->>'persistence_request_id')::uuid\n              AND s.local_path IS NOT NULL AND j.data->>'sourceId'=r.source_id\n              AND r.operation='put_page' AND r.state='committed' AND r.recovery IS NULL\n              AND j.data->>'slug'=r.slug\n              AND j.idempotency_key='facts-absorb:write:' || r.id::text)) IS NOT TRUE)\n",
}
import os, sys, json, re, subprocess, hashlib, traceback
from pathlib import Path
from gbrain_setup import (
    sql,
    private_record,
    reservation,
    home,
    verify_writer,
    sources,
    BACKUP_BINDING,
)
from gbrain_schema import require_quiet

mode = sys.argv[1]


def run(*a):
    p = subprocess.run(a, capture_output=True, text=True, timeout=120)
    if p.returncode:
        print(
            "exit",
            p.returncode,
            sorted(
                set(
                    re.findall(r"\b(?:[a-z]+_){1,5}[a-z]+\b", p.stderr + " " + p.stdout)
                    & set(
                        "recovery_required ownership_reservation_missing physical_root_directory_changed invalid_params writer_transfer_conflict writer_admin_state_changed git_push_unavailable checkout_git_missing git_branch_unborn writer_registration_required".split()
                    )
                )
            ),
        )
        print(
            "reason",
            sorted(
                set(re.findall(r"[a-z]+", (p.stdout + p.stderr).lower()))
                & set(
                    "writer invalid missing unknown denied register required git shared error path source key ownership lock failed command pending permission argument exists".split()
                )
            ),
        )
        raise RuntimeError()
    return p.stdout.strip()


def wr(*a):
    return json.loads(
        run("gbrain", "sources", "writer", *a, "--brain", "host", "--json")
    )


def status(s, state="active"):
    x = wr("status", s)
    assert (
        x["mode"] == "managed"
        and not x.get("mode_problem")
        and not x["admin_lock"]["locked"]
        and not x["blocking_effects"]
    )
    (b,) = [r for r in x["bindings"] if r["source_id"] == s]
    assert (
        b["state"] == state
        and b["owner_host_id"] == x["local_host_id"]
        and x["admin_state"]
    )
    return (
        b,
        x["admin_state"],
        [v["state"] for v in x["onboarding"]["sources"] if v["source_id"] == s],
    )


def recover(s):
    b, a, v = status(s)
    root = Path(b["local_path"])
    stamp, _ = private_record(root / ".gbrain-owner.json")
    parent, raw = private_record(reservation(root))
    assert all(
        stamp[k] == parent[k] and stamp[k]
        for k in ("brainId", "token", "worktreeId", "root")
    )
    assert (
        root.resolve(strict=True) == root
        and b["worktree_id"] == stamp["worktreeId"]
        and str(root) == stamp["root"]
    )
    assert parent["hostId"] == b["owner_host_id"]
    if s == "brain":
        assert (
            root == Path("/source/brain")
            and raw
            == (home() / "persistence/source-parent-reservation.json").read_bytes()
        )
    elif s == "default":
        assert home() in root.parents and str(root) == next(
            r["local_path"] for r in rows if r["id"] == s
        )
    else:
        assert root == home() / "field" / s
    assert v != ["ready"]
    assert v == ["recovery_required"] and str(stamp["inode"]) != str(root.stat().st_ino)

    def op(phase, admin, *extras):
        return [
            "transfer",
            phase,
            s,
            "--self-transfer",
            "--confirm-relocated-root",
            "--admin-intent",
            "writer_transfer_" + phase,
            "--expected-state",
            admin,
            *extras,
        ]

    args = op("prepare", a)
    d = wr(*args, "--dry-run")
    assert (
        d["dry_run"]
        and d["relocated"]
        and d["binding"]["worktree_id"] == b["worktree_id"]
        and not d.get("untracked_files")
    )
    digest = d["manifest"]["digest"]
    assert re.fullmatch("[a-f0-9]{64}", digest)
    print("preview", d["manifest"].keys(), flush=True)
    if mode == "preview":
        return
    made = wr(*args)
    assert made["prepared"]
    assert made["manifest"]["digest"] == digest
    assert made["manifest"]["file_count"] == d["manifest"]["file_count"]
    assert not made.get("untracked_files")
    mid, a, _ = status(s, "draining")
    assert mid["manifest_digest"] == digest and mid["owner_epoch"] == b["owner_epoch"]
    args = op(
        "accept",
        a,
        "--path",
        str(root),
        "--expected-epoch",
        str(b["owner_epoch"]),
        "--manifest",
        digest,
    )
    d = wr(*args, "--dry-run")
    assert (
        d["dry_run"]
        and d["manifest_matches"]
        and d["current"]["worktree_id"] == b["worktree_id"]
    )
    done = wr(*args)
    assert done["transferred"]
    z, _, v = status(s)
    assert v == ["ready"] and int(z["owner_epoch"]) == int(b["owner_epoch"]) + 1
    assert all(
        z[k] == b[k]
        for k in (
            "source_id",
            "local_path",
            "owner_host_id",
            "worktree_id",
            "source_incarnation",
        )
    )
    assert str(private_record(root / ".gbrain-owner.json")[0]["inode"]) == str(
        root.stat().st_ino
    )
    if s == "brain":
        current, data = private_record(reservation(root))
        if data != raw:
            assert set(parent) == set(current)
            assert {k for k in parent if parent[k] != current[k]} <= {
                "initialBirth",
                "initialInode",
                "initialDevice",
            }
            assert str(root.stat().st_ino) == str(current["initialInode"])
            from gbrain_setup import atomic

            atomic(Path("/field/prior"), raw, replace=False)
            atomic(home() / "persistence/source-parent-reservation.json", data)
        assert verify_writer(s, root) == str(root)
    print("OBS recovered", flush=True)


from http.client import HTTPSConnection
import ssl, urllib.parse, uuid, time


def http(path, obj, token=None):
    auth = path == "/token"
    data = urllib.parse.urlencode(obj) if auth else json.dumps(obj)
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/x-www-form-urlencoded"
        if auth
        else "application/json",
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    c = HTTPSConnection(
        "127.0.0.1",
        3132,
        context=ssl.create_default_context(cafile="/data/aio/caddy/certs/ca.pem"),
        timeout=80,
    )
    c.request("POST", path, data.encode(), headers)
    r = c.getresponse()
    raw = r.read()
    c.close()
    if r.status not in (200, 202, 204):
        print("HTTP", path, r.status)
        raise ValueError()
    return raw


def rpc(token, method, **params):
    obj = {"jsonrpc": "2.0", "method": method, "params": params}
    if not method.startswith("notifications"):
        obj["id"] = 4
    raw = http("/mcp", obj, token)
    if "id" not in obj:
        return
    events = [json.loads(x[5:]) for x in raw.splitlines() if x.startswith(b"data:")]
    return next(x for x in events or [json.loads(raw)] if x.get("id") == 4)


def client(source, index, scope):
    path = Path("/field") / ("field-jm5dnf-" + str(index))
    if not path.exists():
        assert mode == "write"
        out = run(
            "gbrain",
            "auth",
            "register-client",
            path.name,
            "--grant-types",
            "client_credentials",
            "--scopes",
            scope,
            "--source",
            source,
            "--federated-read",
            source,
        )
        pair = {
            k: re.search("Client " + v + r":\s+(\S+)", out)[1]
            for k, v in [("client_id", "ID"), ("client_secret", "Secret")]
        }
        with path.open("x") as f:
            os.fchmod(f.fileno(), 0o600)
            json.dump(pair, f)
    pair = json.loads(path.read_text())
    token = json.loads(
        http("/token", dict(pair, grant_type="client_credentials", scope=scope))
    )["access_token"]
    assert "result" in rpc(
        token,
        "initialize",
        protocolVersion="2025-06-18",
        capabilities={},
        clientInfo={"name": "lab", "version": "1"},
    )
    rpc(token, "notifications/initialized")
    return token


def tool(tok, name, source, deny=False, **args):
    x = rpc(tok, "tools/call", name=name, arguments=dict(args, source_id=source))
    err = "error" in x or x.get("result", {}).get("isError", False)
    if bool(err) != deny:
        print(
            name,
            "error",
            bool(err),
            sorted(
                set(re.findall("[a-z]+_[a-z_]+", json.dumps(x)))
                & set(
                    "invalid_params invalid_request writer_registration_required page_not_found insufficient_scope recovery_required unknown_source revision_conflict forbidden access_denied permission_denied expected_revision write_claim_lost source_not_allowed".split()
                )
            ),
        )
        raise ValueError()
    return json.dumps(x)


def test(i, s):
    slug = "field-jm5dnf-" + str(i)
    body = "A peregrine falcon dives at high velocity over the salt marsh to capture migrating shorebirds. Coastal raptor migration survey."
    marker = "TidalFalcon" + str(i)
    doc = (
        "---\ntitle: "
        + marker
        + "\ntype: note\n---\n\n# "
        + marker
        + "\n\n"
        + body
        + "\n"
    )
    rw = client(s, i, "read write")
    read = client(s, i + 10, "read")
    print("OAuth", i, flush=True)
    if mode in ("write", "edit", "verify"):
        tool(
            read,
            "put_page",
            s,
            True,
            slug=slug + "-denied",
            content=doc,
            request_id=str(uuid.uuid4()),
        )
        if (
            mode == "write"
            and sql(
                "select count(*) from pages where source_id=:'src' and slug=:'slug'",
                src=s,
                slug=slug,
            )
            == "0"
        ):
            tool(
                rw, "put_page", s, slug=slug, content=doc, request_id=str(uuid.uuid4())
            )
    for tok in (read, rw):
        assert marker in tool(tok, "get_page", s, slug=slug, include_content=True)
    other = "brain" if i else local[0]
    tool(
        read,
        "get_page",
        other,
        True,
        slug="field-jm5dnf-" + str(0 if i else 1),
        include_content=True,
    )
    root = next(x["local_path"] for x in sources() if x["id"] == s)
    assert marker in (Path(root) / (slug + ".md")).read_text()
    assert sql("select count(*) from pages where slug=:'x'", x=slug + "-denied") == "0"
    print("read disk scopes", i, flush=True)
    if mode in ("edit", "verify"):

        def current():
            reply = json.loads(
                tool(read, "get_page", s, slug=slug, include_content=True)
            )["result"]
            return json.loads(reply["content"][0]["text"])

        prior = current()
        rev = prior["revision"]
        assert rev and marker in json.dumps(prior)
        tag = "RidgewatchConfirmed"
        if mode == "edit" and tag not in json.dumps(prior):
            tool(
                rw,
                "put_page",
                s,
                slug=slug,
                content=doc + tag + "\n",
                expected_revision=rev,
                request_id=str(uuid.uuid4()),
            )
            new = current()
            assert new["revision"] != rev and tag in json.dumps(new)
            tool(
                rw,
                "put_page",
                s,
                True,
                slug=slug,
                content=doc + "StaleOverwrite\n",
                expected_revision=rev,
                request_id=str(uuid.uuid4()),
            )
            assert current()["revision"] == new["revision"]
            print("stale denied", i)
        assert (
            tag in json.dumps(current())
            and tag in (Path(root) / (slug + ".md")).read_text()
        )
        print("verified edit", i)
    if mode == "search":
        result = tool(
            read,
            "query",
            s,
            query="Which bird of prey hunts wading birds in coastal wetlands?",
            expand=False,
            limit=10,
        )
        print("retrieved", i, slug in result)
        assert slug in result


assert (
    os.getuid() == 99
    and Path("/.dockerenv").exists()
    and Path("/proc/net/route").read_text().count("\n") == 1
)
assert home() == Path("/data/aio/gbrain-home/.gbrain")
local = ["default", "labone", "labtwo", "labthree", "labfour", "labfive"]


def mark(*a):
    print("OBS", *a, flush=True)


def summary():
    mark(
        "counts",
        sql(
            "select count(*),count(local_path),(select count(*) from pages),(select count(*) from persistence_source_bindings),(select count(*) from oauth_clients) from sources"
        ),
    )
    mark(
        "jobs",
        sql(
            "select count(*),count(*) filter(where status='completed') from minion_jobs where idempotency_key='first-boot-sync:brain'"
        ),
    )


if mode == "seed":
    summary()
    if (
        sql(
            "select count(*) from minion_jobs where idempotency_key='first-boot-sync:brain'"
        )
        == "0"
    ):
        mark("submit-sync")
        run(
            "gbrain",
            "jobs",
            "submit",
            "sync",
            "--params",
            json.dumps(
                dict(
                    sourceId="brain",
                    repoPath="/source/brain",
                    noPull=True,
                    noExtract=True,
                    noEmbed=True,
                    auto_embed_backfill=False,
                )
            ),
            "--idempotency-key",
            "first-boot-sync:brain",
            "--follow",
        )
    summary()
    assert (
        sql(
            "select count(*) from minion_jobs where idempotency_key='first-boot-sync:brain' and name='sync' and status='completed' and data->>'sourceId'='brain'"
        )
        == "1"
    )
    mark("add", "dbonly")
    run("gbrain", "sources", "add", "dbonly", "--no-federated")
    for s in local[1:]:
        root = home() / "field" / s
        root.mkdir(parents=True, mode=0o700)
        (root / (s + ".md")).write_text(
            "# Field notes\n\nA synthetic field observation for " + s + ".\n"
        )
        mark("add", s)
        run("gbrain", "sources", "add", s, "--path", str(root), "--no-federated")
        mark("stamp", int((root / ".gbrain-owner.json").exists()))
    summary()
    mode = "write"
rows = sources()
assert (
    any(r["id"] == "dbonly" and r["local_path"] is None for r in rows)
    and len(rows) == 8
    and sorted(r["id"] for r in rows if r["local_path"]) == sorted(["brain"] + local)
)
if mode in ("write", "edit", "verify", "read", "search"):
    for i, s in enumerate(["brain"] + local):
        mark(mode, s)
        test(i, s)
    summary()
if mode == "seed_git":
    require_quiet()
    root = Path("/source/brain")

    def git(*args):
        return run("git", "-C", str(root), *args)

    name = "field-jm5dnf-0.md"
    f = root / name
    assert f.is_file() and not f.is_symlink() and "TidalFalcon0" in f.read_text()
    assert not git("remote") and not git("diff", "--cached", "--name-only")
    old = git("rev-parse", "HEAD")
    if name not in git("ls-files").splitlines():
        assert name in git("ls-files", "--others", "--exclude-standard").splitlines()
        git("add", "--", name)
        assert git("diff", "--cached", "--name-only") == name
        git("commit", "-qm", "Record synthetic MCP seed", "--", name)
        assert git("rev-parse", "HEAD^") == old
        assert git("diff", "--name-only", old, "HEAD") == name
    assert git("show", "HEAD:" + name) == f.read_text().strip()
    git("fsck", "--strict")
    mark("seed-tracked")
if mode in ("preview", "repair"):
    require_quiet()
    for s in ["brain"] + local:
        mark("recover-index", local.index(s) + 1 if s in local else 0)
        recover(s)
    mark("transfers", mode, 7)
if mode in (
    "before",
    "after",
    "final",
    "again",
    "held",
    "compare",
    "cold_final",
    "cold_repeat",
):
    summary()
    require_quiet()
    for s in ["brain"] + local:
        b, a, v = status(s)
        mark("writer", s, int(v == ["ready"]))
        assert v == ["ready"]
        root = Path(b["local_path"])
        assert root == root.resolve(strict=True)
        assert (
            private_record(root / ".gbrain-owner.json")[0]["token"]
            == private_record(reservation(root))[0]["token"]
        )
    checks = {}
    for q in [
        "select id,incarnation,local_path,last_commit from sources order by id",
        "select source_id,scope,client_secret_hash,federated_read,grant_types from oauth_clients order by client_secret_hash",
        "select source_id,slug,source_path,embedding_signature from pages order by source_id,slug",
        "select page_id,model,embedding::text from content_chunks order by page_id,embedding::text",
        "select source_id,worktree_id,source_incarnation from persistence_source_bindings order by source_id",
    ]:
        checks[str(len(checks))] = hashlib.sha256(sql(q).encode()).hexdigest()
    for r in rows:
        if r["local_path"]:
            root = Path(r["local_path"])
            for f in [
                root / ".gbrain-owner.json",
                reservation(root),
                *root.glob("*.md"),
            ]:
                checks[str(f)] = hashlib.sha256(f.read_bytes()).hexdigest()
    checks["git"] = run("git", "-C", "/source/brain", "rev-parse", "HEAD")
    assert not run("git", "-C", "/source/brain", "remote")
    run("git", "-C", "/source/brain", "fsck", "--strict")
    assert (
        run("git", "-C", "/source/brain", "show", "HEAD:orchard.md")
        == Path("/source/brain/orchard.md").read_text().strip()
    )
    for path in [home() / "config.json", Path("/data/aio/caddy/certs/ca.pem")]:
        checks[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    assert (
        sql(
            "select count(distinct p.source_id) from pages p join content_chunks c on p.id=c.page_id where p.slug like 'field-jm5dnf-%' and vector_dims(c.embedding)=768 and vector_norm(c.embedding)>0 and c.model like '%embeddinggemma-2%'"
        )
        == "7"
    )
    mark("vectors", 7)
    ref = Path("/field") / (
        "cold_final"
        if mode in ("cold_final", "cold_repeat")
        else "final"
        if mode in ("final", "again")
        else "before"
    )
    if mode in ("before", "final", "cold_final"):
        with ref.open("x") as f:
            json.dump(checks, f)
    else:
        orig = json.loads(ref.read_text())
        if mode == "compare":
            # The preceding native transfer checks each relocated stamp and epoch.
            for row in rows:
                if row["local_path"]:
                    folder = Path(row["local_path"])
                    for f in (folder / ".gbrain-owner.json", reservation(folder)):
                        del checks[str(f)], orig[str(f)]
        mark(
            "mismatches",
            len(set(orig.items()) ^ set(checks.items())),
            *[k for k in "01234" if orig[k] != checks[k]],
        )
        if orig != checks:
            mark(
                "changed",
                int(orig["git"] != checks["git"]),
                int(
                    orig[str(home() / "config.json")]
                    != checks[str(home() / "config.json")]
                ),
                int(
                    orig["/data/aio/caddy/certs/ca.pem"]
                    != checks["/data/aio/caddy/certs/ca.pem"]
                ),
            )
        assert orig == checks
    mark("snapshot", mode, len(checks))
if mode == "proof":
    primary = json.loads(sql(BACKUP_BINDING, source="brain"))
    for key, q in gates.items():
        value = sql(
            q, target="brain", mount="/source/brain", owner=primary["owner_host_id"]
        )
        mark("gate", key, value)
        assert value == "t"
    mark(
        "waiting",
        sql(
            "select count(*) from minion_jobs where status in ('delayed','waiting') and name='facts-absorb'"
        ),
    )
