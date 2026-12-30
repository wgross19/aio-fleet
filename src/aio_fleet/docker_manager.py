"""Protected selection and replay of the GBrain Docker Manager evidence format."""

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

from aio_fleet import dind_policy as policy
from aio_fleet.evidence_store import _canonical
from aio_fleet.promotion import Hold
from aio_fleet.public_release import DIGEST, SHA
from aio_fleet.qualified_transfer import digest
from aio_fleet.sealed_transfer import _unique

APP = policy.APP
CPU = policy.CPU
REPLAYS = ("dind_compat", policy.MODE)
ROOT = Path("infra/dind-compat/v1")
REFERENCE = "aio-fleet-docker-manager-reference-v1"
REPLAY = "aio-fleet-docker-manager-replay-v1"
# Append-only protected policy by exact signed app source. Entries are either
# "native" or a reviewed (reference file digest, native key, replay key).
# Never derive these from the app checkout, dispatch, operator form or environment.
APPROVALS = {}
CHECKS = (
    "bridge_reachable",
    "port_conflict",
    "custom_owner",
    "read_only_sessions",
    "automation_off",
    "volume_reuse",
    "writer",
    "mcp",
    "tls",
    "clean_shutdown",
    "open_transaction",
    "workload",
    "no_unexpected_volumes",
)
TRACE = ("xml", "fields", "argv", "engine", "runtime")


def pin(obj):
    return digest(_canonical(obj))


def require(value):
    if not value:
        raise Hold("Incomplete or changed Docker Manager compatibility evidence")


def profile():
    files = sorted(p for p in ROOT.iterdir() if p.name != "__pycache__")
    require(files and all(p.is_file() and not p.is_symlink() for p in files))
    inventory = json.loads(
        (ROOT / "matrix.json").read_bytes(), object_pairs_hook=_unique
    )
    require(set(inventory) == {f"{i:02}" for i in range(13)})
    return pin({p.name: digest(p.read_bytes()) for p in files}), inventory


def selection(build):
    if build.get("repo") == APP:
        legacy = APPROVALS.get(build.get("source"))
        if policy.rule_for(build) is not None:
            require(legacy is None)
            return policy.MODE
        return legacy


def challenge(build, revs, native, signed, *, origin=None):
    """Keep the original unversioned form byte-compatible by default."""
    rule = selection(build)
    if rule is None:
        return native
    if rule == "native":
        return {**native, "mode": "native", "schema": 2}
    try:
        if rule == policy.MODE:
            tree, inventory, facts, ident = _inventory(build, revs)
            traces, decision = policy.expectations(
                build, origin, tree, inventory, TRACE
            )
            return _form(build, tree, inventory, facts, ident, traces, decision)
        return _compat(build, revs, rule, signed)
    except (KeyError, ValueError, IndexError, TypeError, OSError, OverflowError) as exc:
        raise Hold("Invalid or missing protected Docker Manager reference") from exc


def _inventory(build, revs):
    tree, inventory = profile()
    saved = sorted(row["revision"] for k, row in inventory.items() if k != "00")
    require(saved == revs and len(set(saved)) == 12)
    ident = build["identity"]
    facts = build["facts"][CPU]
    require(
        set(build["platforms"]) == {CPU}
        and ident["attempt"] == 1
        and type(ident["attempt"]) is int
        and SHA.fullmatch(ident["fleet"])
        and facts["subject"] == build["platforms"][CPU]
        and DIGEST.fullmatch(facts["config"])
    )
    return tree, inventory, facts, ident


def _compat(build, revs, rule, signed):
    reference, key, replay_key = rule
    require(key != replay_key and DIGEST.fullmatch(reference))
    raw = (ROOT.parent / "references" / (reference[7:] + ".json")).read_bytes()
    require(digest(raw) == reference)
    envelope = json.loads(raw, object_pairs_hook=_unique)
    require(set(envelope) == {"document", "signature"})
    doc = envelope["document"]
    signed(key, doc, envelope["signature"], REFERENCE)
    tree, inventory, facts, ident = _inventory(build, revs)
    require(
        set(doc)
        == {
            "app",
            "source",
            "platform",
            "harness",
            "engine",
            "measured_at",
            "expires",
            "cases",
            "interface",
            "version",
        }
    )
    require(
        doc["app"] == APP
        and doc["source"] == build["source"]
        and doc["version"] == build["version"]
        and doc["platform"] == CPU
        and doc["harness"] == tree
        and DIGEST.fullmatch(doc["interface"])
        and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", doc["engine"])
    )
    start, end = (datetime.fromisoformat(doc[k]) for k in ("measured_at", "expires"))
    completed = datetime.fromisoformat(ident["completed"])
    require(
        start.tzinfo and start <= completed < end and end - start <= timedelta(days=90)
    )
    require(isinstance(doc["cases"], dict) and doc["cases"].keys() == inventory.keys())
    for trace in doc["cases"].values():
        require(
            set(trace) == set(TRACE)
            and all(DIGEST.fullmatch(v) for v in trace.values())
        )
    return _form(
        build,
        tree,
        inventory,
        facts,
        ident,
        doc["cases"],
        {
            "schema": 2,
            "mode": "dind_compat",
            "reference": reference,
            "engine": doc["engine"],
            "expires": doc["expires"],
            "interface": doc["interface"],
        },
    )


def _form(build, tree, inventory, facts, ident, traces, decision):
    return {
        **decision,
        "harness": tree,
        "controller": ident["fleet"],
        "attempt": 1,
        "config": facts["config"],
        "layers": None,
        "config_size": None,
        "cases": {
            k: {
                "xml_source": v["source"],
                "revision": v["revision"] if k != "00" else build["source"],
                "expected": pin(traces[k]),
                "trace": dict.fromkeys(TRACE),
                "mutations": None,
                "launches": {
                    phase: dict.fromkeys(
                        ("id", "ready", "stop", "peak", "start", "end")
                    )
                    for phase in (
                        ("fresh", "verify")
                        if k == "00"
                        else ("write", "edit", "verify")
                    )
                },
            }
            for k, v in inventory.items()
        },
        "checks": dict.fromkeys(CHECKS),
        "supplement": dict.fromkeys(("bridge", "custom_owner", "transaction")),
        "receipt": None,
        **({"signature": None} if decision["mode"] == "dind_compat" else {}),
    }


def aggregate(report):
    host = report["docker_man"]
    return {
        "purpose": policy.DOMAIN if host.get("mode") == policy.MODE else REPLAY,
        "report": {
            **report,
            "docker_man": {
                k: v for k, v in host.items() if k not in ("signature", "receipt")
            },
        },
    }


def _observe(report, build, now):
    host = report["docker_man"]
    require(type(host["schema"]) is int and type(host["attempt"]) is int)
    require(
        set(host["checks"]) == set(CHECKS)
        and all(x == "passed" for x in host["checks"].values())
    )
    require(
        type(host["config_size"]) is int
        and 0 < host["config_size"] <= 2**22
        and DIGEST.fullmatch(host["layers"])
    )
    when = datetime.fromisoformat(report["measured_at"])
    require(now < datetime.fromisoformat(host["expires"]))
    first = datetime.fromisoformat(build["identity"]["completed"]).timestamp()
    seen = set()
    for _, case in sorted(host["cases"].items()):
        require(type(case["mutations"]) is int and case["mutations"] == 8)
        require(pin(case["trace"]) == case["expected"])
        rows = case["launches"]
        for name in ("fresh", "write", "edit", "verify"):
            if name not in rows:
                continue
            row = rows[name]
            require(DIGEST.fullmatch(row["id"]) and row["id"] not in seen)
            seen.add(row["id"])
            require(all(type(v) is int and v >= 0 for k, v in row.items() if k != "id"))
            require(
                first <= row["start"] <= row["end"] <= when.timestamp()
                and now.timestamp() - row["start"] <= 72 * 3600
                and row["ready"] <= 130
                and row["stop"] <= 90
                and 0 < row["peak"] <= 2**32
                and row["end"] - row["start"] >= row["ready"] + row["stop"] - 1
            )
            first = row["end"]
    require(len(seen) == 38)


def verify(report, build, now, provenance, signed):
    """Called after exact comparison to the protected challenge."""
    host = report["docker_man"]
    try:
        require(provenance == {"review": "registry-publish", "evidence": pin(report)})
        _observe(report, build, now)
        payload = aggregate(report)
        require(host["receipt"] == pin(payload))
        if host["mode"] == policy.MODE:
            require("signature" not in host)
            # The protected review binds the entire report. The receipt
            # detects drift but does not authenticate the lab operator.
            extra = policy.validate_results(
                host, build, datetime.fromisoformat(report["measured_at"]), now
            )
        else:
            signed(selection(build)[2], payload, host["signature"], REPLAY)
            extra = []
        row = report["platforms"][CPU]
        others = [row["stateful"], row["workload"], *row["upgrades"].values()]
        supplements = [*host["supplement"].values(), *extra]
        require(all(DIGEST.fullmatch(v) for v in supplements))
        independent = {host["receipt"], host["reference"], *supplements}
        if host["mode"] == policy.MODE:
            require(len({part["receipt"] for part in others}) == len(others))
            require(len(_canonical(report)) <= 48000)
        require(
            len(independent) == 5 + len(extra)
            and all(part.get("receipt") not in independent for part in others)
        )
        return {
            "mode": host["mode"],
            "receipt": host["receipt"],
            "reference": host["reference"],
        }
    except (KeyError, TypeError, ValueError, IndexError, OverflowError) as exc:
        raise Hold("Invalid Docker Manager replay") from exc


def _unsealed(host):
    require(host.get("mode") in REPLAYS and host["receipt"] is None)
    if host["mode"] == policy.MODE:
        require("signature" not in host and "verifier" not in host)
    else:
        require(host["signature"] is None)


def import_observations(form, raw, config):
    """Fill only measured fields after an offline comparison. Never sign or approve."""
    host = form["docker_man"]
    data = json.loads(raw, object_pairs_hook=_unique)
    _unsealed(host)
    require(
        set(data) == {"engine", "config", "layers", "cases"}
        and data["engine"] == host["engine"]
    )
    require(data["config"] == host["config"] == digest(config))
    layers = json.loads(config, object_pairs_hook=_unique)["rootfs"]["diff_ids"]
    require(data["layers"] == pin({"layers": layers}))
    require(data["cases"].keys() == host["cases"].keys())
    cases = {}
    for k, case in host["cases"].items():
        row = data["cases"][k]
        require(
            set(row) == {"launches", "trace", "mutations"} and row["mutations"] == 8
        )
        require(case["expected"] == pin(row["trace"]))
        require(row["launches"].keys() == case["launches"].keys())
        for name, launch in row["launches"].items():
            require(launch.keys() == case["launches"][name].keys())
        cases[k] = {**case, **row}
    return {
        **form,
        "docker_man": {
            **host,
            "layers": data["layers"],
            "config_size": len(config),
            "cases": cases,
        },
    }


def check_layers(store, report):
    """The config digest commits to the ordered diff IDs. Reopen it at custody boundaries."""
    host = report.get("docker_man", {})
    if host.get("mode") not in REPLAYS:
        return
    with store.open(host["config"], host["config_size"]) as stream:
        config = json.load(stream, object_pairs_hook=_unique)
    layers = config["rootfs"]["diff_ids"]
    require(
        isinstance(layers, list)
        and layers
        and all(DIGEST.fullmatch(v) for v in layers)
        and pin({"layers": layers}) == host["layers"]
    )


def main(argv=None):
    """Work on a private copy of a packet. Neither operation invokes a signer."""
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("form", type=Path)
    parser.add_argument("output", type=Path)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--observations", type=Path)
    group.add_argument("--records", type=Path)
    group.add_argument("--payload", action="store_true")
    args = parser.parse_args(argv)
    form = json.loads(args.form.read_bytes(), object_pairs_hook=_unique)
    host = form["docker_man"]
    require(
        host.get("mode") in REPLAYS
        and host["schema"] == (3 if host["mode"] == policy.MODE else 2)
        and DIGEST.fullmatch(host["config"])
    )
    if args.records:
        data = policy.import_records(form, args.records)
    elif args.observations:
        config = (
            args.form.parent / "candidate" / "blobs" / "sha256" / host["config"][7:]
        )
        data = import_observations(
            form, args.observations.read_bytes(), config.read_bytes()
        )
    else:
        _unsealed(host)
        data = aggregate(form)
    with args.output.open("xb") as output:
        output.write(_canonical(data))
    if args.payload:
        print("Replay receipt", pin(data))


if __name__ == "__main__":
    main()
