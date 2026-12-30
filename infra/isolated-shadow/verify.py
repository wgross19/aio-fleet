"""Reject unrecognized fields before retaining sanitized evidence."""

import hashlib
import json
import re
import sys
from pathlib import Path
from statistics import median

if not __debug__ or not sys.flags.isolated:
    raise SystemExit("use python3 -IB")


def unique(items):
    result = dict(items)
    assert len(result) == len(items)
    return result


def verify(doc, samples):
    assert set(doc) == {"config", "layers", "engine", "cases"}
    assert (
        doc["config"]
        == "sha256:76e2938e37cc2b584859283060c4b3c35ffd09df5d4d798da2b9bef1183db279"
    )
    assert re.fullmatch(r"28\.5\.2", doc["engine"])
    assert (
        doc["layers"]
        == "sha256:7e347d55d5b9d94f045efce176abdecaf7f5c43f50653e40f0b58dcd1b0fc9ad"
    )
    cases = doc["cases"]
    ref=Path(__file__).resolve().parents[1]/"dind-compat/gbrain-893-traces.json"
    assert hashlib.sha256(ref.read_bytes()).hexdigest()=="288f49aa90feaf3ce51796d95df917a606c3d2b9d349c5b5c24a813ab21b6c0b"
    assert {k:c["trace"] for k,c in cases.items()} == json.loads(ref.read_bytes())
    assert sorted(cases) == [f"{i:02}" for i in range(13)]
    assert all(
        len(s) == 4
        and min(s) > 0
        and s[1] > 2097152
        and s[2] > 1572864
        and s[3] < 9 * 2**30
        for s in samples
    )
    gaps = [b[0] - a[0] for a, b in zip(samples, samples[1:])]
    assert gaps and min(gaps) >= 0 and max(gaps) <= 5
    last = samples[0][0]
    ids = set()
    times = []
    for key, case in sorted(cases.items()):
        assert (
            set(case) == {"launches", "mutations", "trace"} and case["mutations"] == 8
        )
        assert set(case["trace"]) == {"argv", "fields", "xml", "engine", "runtime"}
        assert all(
            re.fullmatch("sha256:[0-9a-f]{64}", v) for v in case["trace"].values()
        )
        phases = ["write", "edit", "verify"] if int(key) else ["fresh", "verify"]
        launches = case["launches"]
        assert set(launches) == set(phases)
        for phase in phases:
            row = launches[phase]
            assert set(row) == {"id", "ready", "start", "end", "peak", "stop"}
            assert (
                re.fullmatch("sha256:[a-f0-9]{64}", row["id"]) and row["id"] not in ids
            )
            ids.add(row["id"])
            assert all(type(v) is int and v >= 0 for k, v in row.items() if k != "id")
            assert last <= row["start"] <= row["end"] <= samples[-1][0] + 1
            assert row["end"] - row["start"] >= row["stop"] + row["ready"] - 1
            assert (
                row["ready"] <= 130 and row["stop"] <= 90 and 0 < row["peak"] <= 2**32
            )
            last = row["end"]
            if phase != "write":
                times.append(row)
    assert len(ids) == 38 and len(times) == 26
    print(
        "Shadow cases",
        len(cases),
        "mutations",
        sum(c["mutations"] for c in cases.values()),
        "unique launches",
        len(ids),
    )
    print("Monitoring samples", len(samples), "maximum gap seconds", max(gaps))
    for k in ("ready", "stop", "peak"):
        vals = [v[k] for v in times]
        print(k, "min / median / max", min(vals), median(vals), max(vals))


if __name__ == "__main__":
    raw = Path(sys.argv[1]).read_bytes()
    lines = Path(sys.argv[2]).read_text().splitlines()
    assert all(re.fullmatch("[0-9]{1,12}( [0-9]{1,12}){3}", s) for s in lines)
    verify(
        json.loads(raw, object_pairs_hook=unique),
        [list(map(int, s.split())) for s in lines],
    )
    print("Shadow only, verified observation SHA-256", hashlib.sha256(raw).hexdigest())
