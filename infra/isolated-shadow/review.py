"""Validate every value before retaining synthetic summaries."""

import hashlib, json, sys, re
from pathlib import Path

assert sys.flags.isolated and __debug__


def unique(items):
    assert len(dict(items)) == len(items)
    return dict(items)


session = None
for key, expected in {
    "bridge": dict(
        port=43100, anonymous=401, conflict=True, reads=18, tls=True, scoped=True
    ),
    "custom_owner": dict(
        uid=1317,
        gid=1428,
        service_uid=99,
        service_gid=100,
        read_only=True,
        retained=True,
        edited=True,
        denied=True,
        quiescent=True,
        automation_off=True,
        verified_mounts=True,
    ),
    "transaction": dict(
        active=True,
        committed=True,
        pending=False,
        clean=True,
        control=True,
        restarted=True,
        recreated=True,
    ),
}.items():
    data = Path(key + ".json").read_bytes()
    obj = json.loads(data, object_pairs_hook=unique)
    assert data == json.dumps(obj, sort_keys=True).encode()
    assert obj.pop("run") == int(__import__("os").environ["GITHUB_RUN_ID"])
    assert obj.pop("build") == "sha256:69c35daf418b30ee6756d8995c2977d18c333348e9bf4ed47f5dcb02ae4867c2"
    stamp = obj.pop("session_hash")
    assert re.fullmatch("[a-f0-9]{64}", stamp) and (not session or stamp == session)
    session = stamp
    assert (
        obj.pop("image")
        == "sha256:76e2938e37cc2b584859283060c4b3c35ffd09df5d4d798da2b9bef1183db279"
    )
    assert obj.pop("test") == key
    if key == "bridge":
        overlap = obj.pop("overlap")
        assert type(overlap) == int and 1 <= overlap <= 6
        print("Overlapping rounds", overlap)
    if key != "custom_owner":
        metric, cap = ("ready_ms", 130001) if key == "bridge" else ("stop_ms", 90000)
        numbers = obj.pop(metric)
        assert len(numbers) == 3 and all(
            type(n) == int and 0 < n < cap for n in numbers
        )
        print(metric, numbers)
    assert json.dumps(obj, sort_keys=True) == json.dumps(expected, sort_keys=True)
    print(key, hashlib.sha256(data).hexdigest())
lines = Path("telemetry").read_text().splitlines()
assert all(re.fullmatch("[0-9]{1,12}( [0-9]{1,12}){3}", line) for line in lines)
rows = [list(map(int, s.split())) for s in lines]
assert len(rows) > 10 and all(
    d > 2097152 and a > 1572864 and 0 < m < 9 * 2**30 for _, d, a, m in rows
)
gaps = [b[0] - a[0] for a, b in zip(rows, rows[1:])]
assert min(gaps) >= 0 and max(gaps) <= 5
print("Monitoring", len(rows), "maximum gap", max(gaps))
