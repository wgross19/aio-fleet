import json, urllib.request as u, time, sys, math


def api(path, data=None):
    req = u.Request(
        "http://127.0.0.1:11434/" + path,
        None if data is None else json.dumps(data).encode(),
        {"Content-Type": "application/json"},
    )
    return json.load(u.build_opener(u.ProxyHandler({})).open(req, timeout=160))


D = "d1-omni:latest"
E = "embeddinggemma-2:740m"
expect = {
    E: "f4981a15b99858ad1f2e0729416e526be7b4f428291b40082b9e4f7b27b5f62f",
    D: "1ba59f63e8363dbec439b18fd03eec16aadfecee48c445f1283dabd00c612ca3",
}
assert api("api/version")["version"] == "0.40.26"
assert {m["name"]: m["digest"] for m in api("api/tags")["models"]} == expect
print("CHECK runtime-pins", flush=True)
start = time.monotonic()
if sys.argv[1] == "d1":
    name = D
    a = api(
        "v1/systemone",
        dict(
            model="d1-omni",
            state=dict(message="Hello, good morning!"),
            questions={
                "yes": dict(
                    type="noul", instructions="Does the message contain a greeting?"
                ),
                "no": dict(
                    type="noul", instructions="Does the message mention a red bicycle?"
                ),
            },
        ),
    )
    assert a["model"] in ["d1-omni", D]
    y = a["answers"]["yes"]["noul"]
    n = a["answers"]["no"]["noul"]
    print("CHECK direct-decision", y, n, flush=True)
    assert y > 0.5 > n
else:
    name = E
    v = api(
        "api/embed",
        dict(
            model=E,
            input=[
                "The kitten visited a veterinarian.",
                "A baker made bread.",
                "pet doctor",
            ],
            options=dict(num_ctx=2048, num_gpu=0, num_thread=1),
            keep_alive="15m",
        ),
    )["embeddings"]
    assert len(v) == 3 and all(len(x) == 768 and all(map(math.isfinite, x)) for x in v)
    scores = [sum(i * j for i, j in zip(x, v[2])) for x in v[:2]]
    print("CHECK direct-embedding", *scores, flush=True)
    assert scores[0] > scores[1]
for retry in range(41):
    ps = api("api/ps")["models"]
    if (
        len(ps) == 1
        and ps[0]["size_vram"] == 0
        and ps[0]["size"] > 0
        and ps[0]["digest"] == expect[name]
    ):
        break
    if retry in (0, 40):
        print(
            "RESIDENT",
            len(ps),
            sum(v["size_vram"] for v in ps),
            sum(v["size"] for v in ps),
            sum(v["digest"] == expect[name] for v in ps),
            flush=True,
        )
    time.sleep(0.25)
assert (
    len(ps) == 1
    and ps[0]["size_vram"] == 0
    and ps[0]["size"] > 0
    and ps[0]["digest"] == expect[name]
)
print(
    "CHECK cpu-only",
    sys.argv[1],
    ps[0]["size"],
    round(time.monotonic() - start, 3),
    flush=True,
)
