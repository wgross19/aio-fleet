"""Only inside an isolated profile lab with synthetic vectors."""

import concurrent.futures as cf
import datetime as dt
import hashlib
import http.client
import json
import math
import os
import random
import re
import ssl
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from pathlib import Path

SCHEMA = sys.argv[2]
assert SCHEMA in {"362", "364"}
RUN = os.getenv("GB_FIELD", "")
HOME = "/data/aio/gbrain-home"
DOCS = Path("/source/brain")
FIELD = Path("/field")
CG = Path("/sys/fs/cgroup")
CA = "/data/aio/caddy/certs/ca.pem"
MODEL = "ollama:embeddinggemma"
TOPICS = [
    (
        "orchard",
        "Pear harvest",
        "pears ripening in the orchard",
        "Fruit from the shaded trees ripened later. Set aside firm pears for the cellar.",
        "crates",
    ),
    (
        "sound",
        "Acoustic rehearsal",
        "acoustic guitar rehearsal set list",
        "The guitar sounded clearer in the smaller hall. Record the encore in a separate take.",
        "tracks",
    ),
    (
        "tides",
        "Coastal field trip",
        "shorebird nests on the dunes",
        "Plover nests were scattered along the dunes. Map the shorebird colony from the boardwalk.",
        "nests",
    ),
    (
        "studio",
        "Pottery workshop",
        "glazed pottery from the kiln",
        "A pale glaze pooled inside the bowls. Compare the finished pottery with the samples from the last kiln firing.",
        "bowls",
    ),
    (
        "bikes",
        "Cycle club",
        "bicycle gears on the hill climb",
        "Riders shifted gears on the hill before the lake. Compare the bicycle route to the riverside path.",
        "riders",
    ),
    (
        "books",
        "Book exchange",
        "donated books in the library",
        "Volunteers sorted the donated library books by genre. Keep large print novels on the lower shelf.",
        "copies",
    ),
    (
        "garden",
        "Pollinator garden",
        "butterflies visiting milkweed flowers",
        "Butterflies visited the milkweed just after sunrise. Count again when the late flowers open.",
        "visits",
    ),
    (
        "kitchen",
        "Bread trial",
        "sourdough bread and rye flour",
        "The sourdough crust on the second loaf was thinner. Use more rye flour in the next bread tasting.",
        "loaves",
    ),
    (
        "camera",
        "Night photography",
        "long exposure photographs of stars",
        "Cold air cleared the sky and the stars became visible. Retain the long exposure photographs alongside the shorter frames.",
        "images",
    ),
    (
        "forge",
        "Museum exhibit",
        "historic railway steam engines",
        "The steam engines arrived by rail from the depot. Label the historic railway photographs before opening.",
        "exhibits",
    ),
    (
        "theatre",
        "Stage costumes",
        "theatre costumes for the ballet",
        "The theatre received the ballet costumes from the dressmakers. Schedule a second fitting before opening night.",
        "garments",
    ),
    (
        "travel",
        "Train itinerary",
        "rail tickets for the mountain journey",
        "The morning mountain train has reserved seats. Collect the rail tickets for the return journey from the station.",
        "tickets",
    ),
]
PLACES = [
    "Alder",
    "Beacon",
    "Cedar",
    "Drift",
    "Eastview",
    "Foxcroft",
    "Greenhaven",
    "Hilltop",
    "Inlet",
    "Juniper",
    "Keel",
    "Lighthouse",
    "Meadows",
    "Norton",
    "Oak",
    "Park",
    "Quarry",
    "Reed",
    "Summit",
    "Valley",
]
KINDS = (
    "Field note",
    "Journal",
    "Planning memo",
    "Daily log",
    "Meeting minutes",
    "Weekly report",
)
TOTAL = 180
EDITS = tuple(range(0, 60, 5))
ADDS = 6


def check(ok, label):
    if not ok:
        raise RuntimeError(label)


def topic(i):
    return TOPICS[(i + 5 * (i // 6)) % len(TOPICS)]


def slug(i):
    return f"journal-{topic(i)[0]}-{i + 1:03d}"


def marker(i):
    return "reference" + hashlib.sha256(slug(i).encode()).hexdigest()[:9]


def article(i, revised=False):
    _, heading, _, note, unit = topic(i)
    day = dt.date(2026, 1, 5) + dt.timedelta(days=7 * (i // 6) + i % 6)
    title = f"{heading} {KINDS[i % 6]} {day}"
    rows = [
        "---",
        "title: " + title,
        "type: note",
        "---",
        "",
        "# " + title,
        "",
        f"{marker(i)}. {note}",
        "",
    ]
    if revised:
        rows += [f"Approved revision {marker(i)} after independent review.", ""]
    rng = random.Random(420000 + i)
    for j, place in enumerate(rng.sample(PLACES, (1, 2, 3, 4, 6, 16)[i % 6])):
        prev, now = rng.randint(10, 90), rng.randint(10, 90)
        rows += [
            "## " + place,
            "",
            f"The {place} team reported {now} {unit} at {9 + j % 8}:00 on {day}, compared with {prev} previously. "
            + rng.choice(
                [
                    "Review this change on Friday.",
                    "A volunteer will confirm the final tally.",
                    "The morning count used a shorter observation period.",
                    "The comparison excludes late arrivals.",
                ]
            ),
            "",
        ]
    return "\n".join(rows)


def run(cmd, text=""):
    r = subprocess.run(
        cmd, input=text, text=True, timeout=40, check=False, capture_output=True
    )
    check(r.returncode == 0, "native-" + cmd[1])
    return r.stdout.strip()


def sql(q):
    return run(
        ["gosu", "postgres", "psql", "-XAtqw", "-v", "ON_ERROR_STOP=1", "-d", "gbrain"],
        q,
    )


def cli(*args):
    return run(["gosu", "gbrain", "env", "HOME=" + HOME, "gbrain", *args])


def register(i):
    scope = "read write" if i == 0 else "read"
    out = cli(
        "auth",
        "register-client",
        "workload-" + str(i),
        "--source",
        "default",
        "--scopes",
        scope,
        "--token-endpoint-auth-method",
        "client_secret_post",
    )
    return [
        re.search(r"Client ID:\s+(\S+)", out)[1],
        re.search(r"Client Secret:\s+(\S+)", out)[1],
        scope,
    ]


def dump(path, data):
    with path.open("x") as f:
        json.dump(data, f, sort_keys=True, separators=(",", ":"))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def report(*args):
    print(*args, flush=True)


def query(path, item, token=None, barrier=None):
    raw = (
        urllib.parse.urlencode(item) if path == "/token" else json.dumps(item)
    ).encode()
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/x-www-form-urlencoded"
        if path == "/token"
        else "application/json",
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    with_connection = http.client.HTTPSConnection(
        "127.0.0.1",
        3132,
        context=ssl.create_default_context(cafile="/data/aio/caddy/certs/ca.pem"),
        timeout=30,
    )
    try:
        with_connection.connect()
        if barrier is not None:
            barrier.wait(timeout=10)
        begin = time.monotonic_ns()
        with_connection.request("POST", path, raw, headers)
        sent = time.monotonic_ns()
        response = with_connection.getresponse()
        payload = response.read()
        end = time.monotonic_ns()
        check(response.status in (200, 202, 204), "HTTPS " + str(response.status))
        return payload, begin, sent, end
    finally:
        with_connection.close()


def client(pair):
    ident, secret, scope = pair
    payload, *_ = query(
        "/token",
        {
            "client_id": ident,
            "client_secret": secret,
            "scope": scope,
            "grant_type": "client_credentials",
        },
    )
    token = json.loads(payload)["access_token"]
    init = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "lifecycle", "version": "1"},
        },
    }
    query("/mcp", init, token)
    query("/mcp", {"jsonrpc": "2.0", "method": "notifications/initialized"}, token)
    return token


def tool(token, name, i, n, barrier=None, revision=None, stale=False):
    args = {"source_id": "default"}
    if name == "query":
        prompt = ("Notes about ", "Recent observations of ", "What changed for ")[
            i // 72
        ]
        args.update(query=prompt + topic(i)[2], limit=8, expand=False)
    else:
        args["slug"] = slug(i)
    if name == "get_page":
        args["include_content"] = True
    if name == "put_page":
        args.update(
            content=article(i, revision is not None),
            content_origin="tool_output",
            request_id=str(uuid.uuid4()),
        )
        if revision:
            args["expected_revision"] = revision
        if stale:
            args["content"] = args["content"].replace(
                "Approved revision", "Stale overwrite"
            )
    payload = {
        "jsonrpc": "2.0",
        "id": n,
        "method": "tools/call",
        "params": {"name": name, "arguments": args},
    }
    body, start, sent, end = query("/mcp", payload, token, barrier)
    lines = [
        json.loads(v[5:].strip()) for v in body.splitlines() if v.startswith(b"data:")
    ]
    msg = next(m for m in (lines or [json.loads(body)]) if m.get("id") == n)
    result = msg["result"]
    text = result["content"][0]["text"]
    rev = None
    if stale:
        check(
            json.loads(text).get("write_error") == "revision_conflict", "stale revision"
        )
    else:
        check(not result.get("isError"), "tool " + name)
        if name == "get_page":
            page = json.loads(text)
            rev = page["revision"]
            content = page["content"]
            check(
                rev and marker(i) in content and "Stale overwrite" not in content,
                "readback",
            )
            if revision:
                check(
                    rev != revision and "Approved revision" in content, "read revision"
                )
        elif name == "query":
            check("journal-" + topic(i)[0] + "-" in text, "retrieval " + topic(i)[0])
        else:
            check('"write_error"' not in text, "write refusal")
    item = {"op": name, "i": i, "begin": start, "sent": sent, "end": end}
    return item, rev


BASE = """ from pages p where p.source_id='default' and p.slug like 'journal-%' """
JOINS = """ from pages p join content_chunks c on c.page_id=p.id where p.source_id='default' and p.slug like 'journal-%' """
VERSIONS = """ from pages p join page_versions v on v.page_id=p.id where p.source_id='default' and p.slug like 'journal-%' """
QUIET = """BEGIN READ ONLY;
SELECT value AS native_schema FROM public.config WHERE key = 'version';
SELECT
 (SELECT count(*) FROM public.persistence_requests
   WHERE state IN ('queued','deferred','running','recovering') OR recovery IS NOT NULL) AS writes,
 (SELECT count(*) FROM public.persistence_effects
   WHERE state IN ('queued','running') OR recovery IS NOT NULL
     OR (state='failed' AND kind IN ('git','embedding') AND NOT (data ? 'settled')
         AND data @> '{"parked":[{"error_code":"withdrawal_mirror_failed"}]}'::jsonb)) AS effects,
 (SELECT count(*) FROM public.persistence_topology_changes
   WHERE state='recovering' OR recovery IS NOT NULL) AS topology,
 (SELECT count(*) FROM public.persistence_worktree_refreshes
   WHERE state NOT IN ('completed','aborted')) AS refreshes,
 (SELECT count(*) FROM public.persistence_worktrees WHERE state <> 'active') AS inactive,
 (SELECT count(*) FROM public.page_projection_jobs) AS projections;
ROLLBACK;"""


def wait_for_vectors(n):
    for step in range(46):
        if sql(QUIET) == SCHEMA + "\n0|0|0|0|0|0":
            result = sql(
                """select count(distinct p.slug),count(*),count(*) filter (where
            c.embedding is not null and vector_dims(c.embedding)=768 and
            c.model='ollama:embeddinggemma' and p.embedding_signature='ollama:embeddinggemma:768')"""
                + JOINS
            )
            pages, rows, covered = map(int, result.split("|"))
            if pages == n and covered == rows and rows >= pages:
                time.sleep(1)
                if sql(QUIET) == SCHEMA + "\n0|0|0|0|0|0":
                    return rows
        time.sleep(2)
    raise RuntimeError("unfinished effects or incomplete vector coverage")


def revisions():
    return sql(
        "select count(distinct p.slug),count(*),encode(sha256(convert_to(string_agg(to_jsonb(v)::text,',' order by v.id),'UTF8')),'hex')"
        + VERSIONS
    )


def snapshot():
    hashes = hashlib.sha256()
    n = TOTAL + ADDS
    for i in range(n):
        path = DOCS / (slug(i) + ".md")
        raw = path.read_bytes()
        check(
            marker(i).encode() in raw and (b"Approved revision" in raw) == (i in EDITS),
            "disk",
        )
        hashes.update(hashlib.sha256(raw).digest())
    vectors = sql(
        "select encode(sha256(convert_to(string_agg(p.slug||p.embedding_signature||c.model||c.embedding::text,',' order by c.id),'UTF8')),'hex')"
        + JOINS
    )
    history = revisions()
    check(int(history.split("|")[0]) >= len(EDITS), "revision history")
    return {
        "files": hashes.hexdigest(),
        "history": history,
        "vectors": vectors,
        "owner": digest(DOCS / ".gbrain-owner.json"),
        "ca": digest(Path(CA)),
    }


def size():
    return sum(
        int(t.split()[0]) * 1024
        for t in run(["du", "-sk", "/data/aio", "/source/brain"]).splitlines()
    )


def stat():
    return {
        k: int(v)
        for k, v in (row.split() for row in (CG / "cpu.stat").read_text().splitlines())
    }["usage_usec"]


def percentile(values, fraction):
    return round(sorted(values)[math.ceil(len(values) * fraction) - 1] / 1e6, 2)


def timed(token, name, i, n, barrier, rev):
    return tool(token, name, i, n, barrier, rev)


def exercise(tokens):
    rounds = []
    rev = {}
    before = size()
    startcpu = stat()
    begin = time.time_ns()
    with cf.ThreadPoolExecutor(max_workers=3) as pool:
        for k in range(60):
            # The first reader covers a different article on every request.
            # Every fifth article is edited in the following round.
            work = [
                ("get_page", k + 120, None),
                ("get_page", k, None),
                ("get_page", 60 + k, None),
            ]
            if k % 5 == 1:
                work[0] = ("put_page", k - 1, rev[k - 1])
            if k % 5 == 2:
                work[0] = ("get_page", k - 2, rev[k - 2])
            if k % 10 == 4:
                work[0] = ("put_page", TOTAL + k // 10, None)
            if k % 2 == 0:
                work[2] = ("query", 3 * k, None)
            barrier = threading.Barrier(3)
            calls = [
                pool.submit(timed, tokens[j], op, i, 1000 + k * 3 + j, barrier, r)
                for j, (op, i, r) in enumerate(work)
            ]
            items = [t.result() for t in calls]
            rev[k] = items[1][1]
            rounds.append([t[0] for t in items])
            if k % 15 == 14:
                report("CHECK mixed-rounds", k + 1)
    end = time.time_ns()
    cpu = stat() - startcpu
    after = size()
    rows = [r for group in rounds for r in group]
    triples = sum(
        max(t["sent"] for t in group) < min(t["end"] for t in group) for group in rounds
    )
    check(triples > 0, "no 3-way overlap")
    stats = {}
    for name in ("get_page", "put_page", "query"):
        times = [r["end"] - r["begin"] for r in rows if r["op"] == name]
        stats[name] = [
            len(times),
            percentile(times, 0.5),
            percentile(times, 0.95),
            percentile(times, 1),
        ]
    check([s[0] for s in stats.values()] == [132, 18, 30], "mix")
    return {
        "rounds": rounds,
        "triple_overlap": triples,
        "begin_ns": begin,
        "end_ns": end,
        "cpu_usec": cpu,
        "latency_count_p50_p95_max_ms": stats,
        "records": TOTAL,
        "requests": len(rows),
        "concurrency": 3,
        "errors": 0,
        "before_bytes": before,
        "after_bytes": after,
        "growth_bytes": max(0, after - before),
    }, rev


def ensure():
    check(
        sys.flags.isolated and __debug__ and re.fullmatch(r"@SESSION@", RUN),
        "session",
    )
    check(
        Path("/.dockerenv").exists()
        and (CG / "memory.max").read_text().strip() == "4294967296",
        "resource",
    )
    check(
        os.environ["OLLAMA_BASE_URL"] == "http://127.0.0.1:11434/v1", "local provider"
    )
    check(os.environ["AIO_BACKGROUND_TASKS"] == "false", "background")
    check(
        (HOME + "/.gbrain") == str(Path(HOME + "/.gbrain").resolve())
        and DOCS.resolve() == DOCS,
        "paths",
    )
    cfg = json.loads(Path(HOME + "/.gbrain/config.json").read_bytes())
    check(
        cfg["embedding_model"] == MODEL and cfg["embedding_dimensions"] == 768, "model"
    )
    check(sql("select local_path from sources where id='default'") == str(DOCS), "docs")
    check(sql("select value from config where key='version'") == SCHEMA, "schema")


def main(mode):
    os.umask(0o077)
    ensure()
    witness = FIELD / "workload.json"
    private = FIELD / "client"
    if mode == "workload":
        check(not witness.exists() and not private.exists(), "new case")
        check(sql("select count(*)" + BASE) == "0", "no prior records")
        pairs = [register(i) for i in range(3)]
        dump(private, {"session": RUN, "pairs": pairs})
        tokens = list(map(client, pairs))
        check(len(set(tokens)) == 3, "distinct clients")
        initial = size()
        start = time.monotonic()
        for i in range(TOTAL):
            tool(tokens[0], "put_page", i, i + 12)
            if (i + 1) % 30 == 0:
                report("CHECK seeded", i + 1, round(time.monotonic() - start, 2))
        count = wait_for_vectors(TOTAL)
        report("CHECK documents", TOTAL, "vectors", count)
        data, rev = exercise(tokens)
        count = wait_for_vectors(TOTAL + ADDS)
        prior = snapshot()
        # A failed old-revision edit must leave version rows and current content unchanged.
        _, old = tool(tokens[1], "get_page", 0, 1800, revision=rev[0])
        tool(tokens[0], "put_page", 0, 1801, revision=rev[0], stale=True)
        _, now = tool(tokens[1], "get_page", 0, 1802, revision=rev[0])
        check(old == now and snapshot() == prior, "stale edit")
        report(
            "CHECK stale edit refused, versions unchanged",
            prior["history"].split("|")[:2],
        )
        peak = int((CG / "memory.peak").read_text())
        check(0 < peak <= 4294967296, "peak")
        data.update(
            session=RUN,
            initial_bytes=initial,
            peak_bytes=peak,
            final_records=TOTAL + ADDS,
            vectors=count,
            snapshot=prior,
            stale_unchanged=True,
            seed_cpu_included=False,
        )
        dump(witness, data)
        report(
            "CHECK records",
            TOTAL,
            "final",
            TOTAL + ADDS,
            "requests",
            data["requests"],
            "errors",
            data["errors"],
            "concurrency",
            data["concurrency"],
            "triple_overlap",
            data["triple_overlap"],
            "vectors",
            count,
        )
        report(
            "CHECK count_p50_p95_max_ms",
            json.dumps(data["latency_count_p50_p95_max_ms"], separators=(",", ":")),
        )
        report(
            "CHECK timed_ms",
            (data["end_ns"] - data["begin_ns"]) // 1000000,
            "cpu_usec",
            data["cpu_usec"],
            "storage_bytes",
            initial,
            data["before_bytes"],
            data["after_bytes"],
            "peak",
            peak,
            "growth",
            data["growth_bytes"],
        )
    elif mode == "verify":
        data = json.loads(witness.read_bytes())
        creds = json.loads(private.read_bytes())
        check(data["session"] == creds["session"] == RUN, "session mismatch")
        check(wait_for_vectors(TOTAL + ADDS) == data["vectors"], "vectors")
        check(snapshot() == data["snapshot"], "persistent records")
        tokens = list(map(client, creds["pairs"]))
        for i in EDITS + tuple(range(TOTAL, TOTAL + ADDS)):
            tool(tokens[i % 3], "get_page", i, 1900 + i)
        for i in range(6):
            tool(tokens[1], "query", i, 2200 + i)
        check(snapshot() == data["snapshot"], "after checks")
        report(
            "CHECK original clients, file hashes, owner, versions, vectors, TLS and retrieval after recreation"
        )
    else:
        raise ValueError("mode")
    report("CHECK workload sha256", digest(witness))
    report("PASS-" + mode)


if __name__ == "__main__":
    try:
        main(sys.argv[1] if len(sys.argv) > 1 else "workload")
    except Exception as e:  # noqa: BLE001 - redact all exception details
        tb = e.__traceback__
        while tb.tb_next:
            tb = tb.tb_next
        print(
            "CHECK HOLD",
            type(e).__name__,
            tb.tb_lineno,
            str(e) if type(e) is RuntimeError else "",
            flush=True,
        )
        sys.exit(1)
