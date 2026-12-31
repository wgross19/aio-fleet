import json, re, hashlib
from pathlib import Path

phase = "@PHASE@"
data = json.loads(Path("outcome.json").read_bytes())
ident = json.loads(Path("identity.json").read_bytes())
assert ident["attempt"] == 1 and ident["run"] > int("@RUN@")
cases = {
    "continuity": ["continuity"],
    "models": ["decision", "provider", "semantic", "options"],
    "workload": ["consent", "segment", "backupcheck", "workload", "verify"],
    "history": ["history"],
}[phase]
assert set(data) == {
    "observations",
    *{
        "continuity": ["verified"],
        "history": ["recovered", "retrieved", "snapshots", "transfers"],
        "models": ["pins"],
        "workload": ["metrics"],
    }[phase],
}
assert sorted(data["observations"]) == sorted(cases)
assert all(re.fullmatch("[a-f0-9]{64}", v) for v in data["observations"].values())
if phase == "continuity":
    assert data["verified"] == Path("tools/predecessors").read_text().splitlines()
if phase == "history":
    assert all(
        type(data[x]) is int for x in ("recovered", "retrieved", "snapshots")
    ) and all(type(x) is int for x in data["transfers"])
    assert (
        data["recovered"] == 7
        and data["retrieved"] == 28
        and data["transfers"] == [2, 1]
        and data["snapshots"] >= 8
    )
if phase == "workload":
    m = data["metrics"]
    assert set(m) == {
        "records",
        "requests",
        "errors",
        "concurrency",
        "growth_bytes",
        "peak_bytes",
        "triple_overlap",
        "final_records",
    }
    assert (
        all(type(v) is int for v in m.values())
        and m["requests"] == 180
        and m["concurrency"] == 3
        and m["records"] == 180
        and m["final_records"] >= m["records"]
        and m["errors"] == 0
        and m["triple_overlap"] > 0
        and 0 < m["peak_bytes"] <= 4294967296
        and m["growth_bytes"] > 0
    )
if phase == "models":
    assert data["pins"] == {
        "d1": "1ba59f63e8363dbec439b18fd03eec16aadfecee48c445f1283dabd00c612ca3",
        "gem": "f4981a15b99858ad1f2e0729416e526be7b4f428291b40082b9e4f7b27b5f62f",
    }
raw = Path("telemetry").read_bytes()
rows = [list(map(int, s.split())) for s in raw.splitlines()]
assert len(rows) > 10 and all(
    d > 2097152 and a > 1572864 and 0 < m < 9 * 2**30 for t, d, a, m in rows
)
assert all(0 <= b[0] - a[0] <= 5 for a, b in zip(rows, rows[1:]))
print("Verified", phase, len(rows), "samples", hashlib.sha256(raw).hexdigest())
