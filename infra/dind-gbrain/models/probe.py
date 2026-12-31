import sys, hashlib, time
import os, subprocess as sp, uuid, json, urllib.request as u, math, re
from pathlib import Path

model = "embeddinggemma-2:740m"
url = "http://127.0.0.1:11434/api/"
assert os.environ["GB_FIELD"] == "@SESSION@"
home = "/data/aio/gbrain-home"


def run(args, inp=""):
    r = sp.run(args, input=inp, text=True, capture_output=True, timeout=55)
    if r.returncode:
        print(
            "failed",
            args[1],
            r.returncode,
            re.findall(
                "unreachable|unavailable|error|unsupported|dimension|unknown|invalid|refused|timeout|permission|missing",
                r.stderr.lower(),
            )[:8],
        )
        raise RuntimeError
    return r.stdout.strip()


def cli(*args, inp=""):
    return run(["gosu", "gbrain", "env", "HOME=" + home, "gbrain", *args], inp)


def sql(q):
    return run(
        ["gosu", "postgres", "psql", "-XAtq", "-v", "ON_ERROR_STOP=1", "-d", "gbrain"],
        q,
    )


def api(path, obj=None):
    req = u.Request(
        url + path,
        json.dumps(obj).encode() if obj else None,
        {"Content-Type": "application/json"},
    )
    return json.load(u.build_opener(u.ProxyHandler({})).open(req, timeout=30))


assert any(
    m["digest"] == "f4981a15b99858ad1f2e0729416e526be7b4f428291b40082b9e4f7b27b5f62f"
    and m["name"] == model
    for m in api("tags")["models"]
)
assert sql("SELECT value FROM public.config WHERE key='version'") == "364"
cfg = json.loads(Path(home + "/.gbrain/config.json").read_text())
print("config", cfg.get("embedding_model"), cfg.get("embedding_dimensions"), flush=True)
assert (
    cfg.get("embedding_model") == "ollama:" + model
    and cfg.get("embedding_dimensions") == 768
)
docs = [
    (
        "case-amber",
        "A veterinarian treated a kitten for fleas and gave the young feline its rabies vaccine.",
        "pet doctor immunizing cats",
    ),
    (
        "case-cobalt",
        "An electrician replaced a tripped circuit breaker inside the distribution panel after an overload.",
        "restoring household power after blown fuse",
    ),
    (
        "case-jade",
        "The baker kneaded dough with yeast and waited for it to rise before placing the loaf in a hot oven.",
        "making sourdough bread",
    ),
]
for slug, body, q in docs:
    if sys.argv[1] != "seed":
        continue
    cli(
        "put",
        slug,
        "--source-id",
        "default",
        "--content-origin",
        "tool_output",
        "--request-id",
        str(uuid.uuid4()),
        inp=f"---\ntitle: {slug}\ntype: note\n---\n\n# {slug}\n\n{body}\n",
    )
    print("put", slug, flush=True)
base = " from content_chunks c join pages p on c.page_id=p.id where p.source_id='default' and p.slug in ('case-amber','case-jade','case-cobalt')"
for attempt in range(41):
    rows = sql(
        "select p.slug,c.model,p.embedding_signature,vector_dims(c.embedding)"
        + base
        + " order by p.slug"
    ).splitlines()
    if (
        len(rows) == 3
        and {s.split("|")[0] for s in rows} == {s for s, b, q in docs}
        and all(
            s.split("|")[1:] == ["ollama:" + model, "ollama:" + model + ":768", "768"]
            for s in rows
        )
    ):
        break
    time.sleep(3)
else:
    raise RuntimeError("incomplete vectors")
print("complete", attempt, rows, flush=True)


def digest():
    return hashlib.sha256(
        sql(
            "select p.slug,p.embedding_signature,c.model,c.embedding::text"
            + base
            + " order by p.slug,c.embedding::text"
        ).encode()
    ).hexdigest()


fingerprint = digest()
ref = Path("/field/vectors.sha256")
if sys.argv[1] == "seed":
    with ref.open("x") as w:
        w.write(fingerprint)
else:
    assert ref.read_text() == fingerprint
print("vector digest", fingerprint, flush=True)
for slug, body, q in docs:
    result = cli("query", q, "--json", "--limit", "3", "--no-expand")
    ranked = re.findall("case-(?:amber|cobalt|jade)", result)
    print("native", slug, ranked[:3], flush=True)
    v = api(
        "embed",
        {
            "model": model,
            "input": "task: search result | query: " + q,
            "keep_alive": "15m",
        },
    )["embeddings"][0]
    assert len(v) == 768 and all(math.isfinite(x) for x in v)
    scores = sql(
        "select p.slug,round((1-(c.embedding <=> '"
        + json.dumps(v)
        + "'::vector))::numeric,5) as sim"
        + base
        + " order by sim desc"
    ).splitlines()
    print("cosine", scores, flush=True)
    assert (
        ranked
        and ranked[0] == slug
        and scores[0].split("|")[0] == slug
        and float(scores[0].split("|")[1]) > float(scores[1].split("|")[1])
    )
assert digest() == fingerprint
print("verified")
assert not any(cfg.get(k) for k in ("chat_model", "expansion_model"))
print("OBS chat-unset")
sys.path.insert(0, "/usr/local/lib")
import gbrain_settings as settings

args, flags = settings.fresh_options(dict(CHAT_MODEL="ignored"))
assert "--chat-model" not in args and not any(
    k.startswith(("cycle.", "autopilot.")) for k in flags
)
args, flags = settings.fresh_options(
    dict(
        CHAT_PROVIDER="ollama",
        CHAT_MODEL="synthetic",
        OLLAMA_BASE_URL="http://127.0.0.1:11434",
        PARSER_PROBE_ENABLED="true",
    )
)
assert (
    args.count("ollama:synthetic") == 2
    and flags["autopilot.conversation_parser_probe.enabled"] == "true"
)
print("OBS opt-in")
for slug, body, q in docs:
    vec = api("embed", {"model": model, "input": "task: search result | query: " + q})[
        "embeddings"
    ][0]
    expr = "embedding <=> '" + json.dumps(vec) + "'::vector"
    qry = (
        "select c.page_id,"
        + expr
        + " as score from content_chunks c where c.embedding is not null and c.page_id in (select id from pages where source_id='default' and slug like 'case-%') order by "
        + expr
        + " limit 3"
    )

    def scan(setting):
        cmd = "begin read only;" + setting + ";"
        plan = sql(cmd + "explain (analyze,buffers,format json) " + qry + ";rollback")
        return plan, sql(cmd + qry + ";rollback")

    exact, a = scan("set local enable_indexscan=off;set local enable_bitmapscan=off")
    fast, b = scan(
        "set local enable_seqscan=off;set local enable_sort=off;set local enable_hashjoin=off;set local enable_mergejoin=off"
    )
    print(
        "OBS plan",
        slug,
        "idx_chunks_embedding" in fast,
        "Seq Scan" in exact,
        a == b,
        len(a.splitlines()),
        flush=True,
    )
    assert (
        "idx_chunks_embedding" in fast
        and "idx_chunks_embedding" not in exact
        and "Seq Scan" in exact
        and a == b
        and len(a.splitlines()) == 3
    )
assert digest() == fingerprint
print("OBS index-matched")
