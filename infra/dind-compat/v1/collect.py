"""Only emit sanitized observations. External checks must remain pending."""

import hashlib
import json
import re
import sys
from pathlib import Path

if not __debug__ or not sys.flags.isolated:
    raise SystemExit("Use python3 -IB")


def pin(value):
    return (
        "sha256:"
        + hashlib.sha256(
            json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    )


def collect():
    cases = {}
    seen = set()
    prev = int(Path("began").read_text())
    engine = Path("engine").read_text().strip()
    assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", engine)
    layers = json.loads(Path("layers").read_bytes())
    assert layers and all(re.fullmatch("sha256:[a-f0-9]{64}", x) for x in layers)
    for index in range(13):
        key = f"{index:02}"
        cycle = ["write", "edit", "verify"] if index else ["fresh", "verify"]
        trace = json.loads(Path(f"state/{key}.trace").read_bytes())
        assert set(trace) == {"xml", "fields", "argv", "engine"} and all(
            re.fullmatch("sha256:[a-f0-9]{64}", x) for x in trace.values()
        )
        launches = {}
        schemas = []
        for phase, line in zip(
            cycle, Path(key + ".rows").read_text().splitlines(), strict=True
        ):
            case, action, schema, start, end, ready, stop, peak = line.split()
            assert case == key and action == phase
            assert int(schema) == (
                (343 if index <= 4 else 362) if phase == "write" else 364
            )
            schemas.append(int(schema))
            assert (
                prev <= int(start) <= int(end)
                and 0 <= int(ready) <= 130
                and 0 <= int(stop) <= 90
                and 0 < int(peak) <= 2**32
            )
            prev = int(end)
            cid = Path(key + "-" + phase + ".id").read_text().strip()
            assert re.fullmatch("[a-f0-9]{64}", cid) and cid not in seen
            seen.add(cid)
            launches[phase] = dict(
                id=pin({"id": cid}),
                start=int(start),
                end=int(end),
                ready=int(ready),
                stop=int(stop),
                peak=int(peak),
            )
        # Ordered lifecycle events are verified by observe.awk and the runtime
        # probes before this collector runs. Exclude session IDs and timings.
        trace["runtime"] = pin(
            dict(
                phases=cycle,
                schemas=schemas,
                checks=["writer", "tls", "mcp", "identity", "shutdown", "storage"],
            )
        )
        cases[key] = dict(trace=trace, launches=launches, mutations=8)
    assert len(seen) == 38
    return dict(
        engine=engine, config="@IMAGE@", layers=pin({"layers": layers}), cases=cases
    )


if __name__ == "__main__":
    result = collect()
    with Path("observations.json").open("x") as stream:
        json.dump(result, stream, sort_keys=True)
