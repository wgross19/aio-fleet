"""Protected, source-specific DinD qualification. No input may opt a build in."""

import itertools
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from aio_fleet.evidence_store import _canonical
from aio_fleet.promotion import Hold
from aio_fleet.public_release import DIGEST
from aio_fleet.qualified_transfer import digest
from aio_fleet.sealed_transfer import _unique

MODE = "dind_verified"
DOMAIN = "aio-fleet-dind-verified-v1"
APP = "wgross19/gbrain-aio"
CPU = "linux/amd64"
SOURCE = "27d08e73d61d0d0bde47d0bdf574b16db7cc68bf"


@dataclass(frozen=True)
class Transition:
    version: str
    reservation: str
    ledger: str
    origin: str
    harness: str
    traces: str
    reference: str
    engine: str
    excluded_run: int
    excluded_controller: str


# Append only. Eligibility is distinct from verifier enrollment. Never permit
# an operator-supplied trust root, source, comparison file or mode.
RULES = {
    SOURCE: Transition(
        version="v0.60.893.0-aio.1",
        reservation="a7761f7a31feff1500a3a35dfa418abddd987498e028fadcfa55e3e1eb8d36fe",
        ledger="c02ed5439694793e7481f711cd48b1a809c62807",
        origin="sha256:69d32483f4b78eaabd297d87361923c21f9502a1eca5838e5edd5f6c31fa6dae",
        harness="sha256:4f90f31847783d0e66c9853934449de621742b874feb4974c28445011a1d9818",
        traces="infra/dind-compat/gbrain-893-traces.json",
        reference="sha256:288f49aa90feaf3ce51796d95df917a606c3d2b9d349c5b5c24a813ab21b6c0b",
        engine="28.5.2",
        excluded_run=52589342681,
        excluded_controller="6eab5b7a745e598386fe0b6e2751b4bfa39567ce",
    )
}
# A separate protected review enrolls an independent verifier by source.
# Value is (public Ed25519 key, valid_from, valid_until), with UTC offsets.
VERIFIERS = {}


def require(ok):
    if not ok:
        raise Hold("Invalid or incomplete protected DinD qualification")


def rule_for(build):
    if build.get("repo") != APP:
        return None
    rule = RULES.get(build.get("source"))
    if rule is None and any(
        build.get("reservation") == r.reservation or build.get("version") == r.version
        for r in RULES.values()
    ):
        raise Hold("DinD transition cannot change signed source")
    return rule


def enrollment(source):
    if source not in VERIFIERS:
        raise Hold("Independent DinD verifier requires protected enrollment")
    try:
        key, start, end = VERIFIERS[source]
        first, last = datetime.fromisoformat(start), datetime.fromisoformat(end)
        require(
            first.tzinfo and last.tzinfo and first < last <= first + timedelta(days=90)
        )
        from aio_fleet.field_evidence import check_key

        check_key(key)
        return key, first, last
    except (TypeError, ValueError, OverflowError) as exc:
        raise Hold("Invalid protected DinD enrollment") from exc


def preflight(repo, source, reservation, ledger_head, now):
    """Only a source-only reservation already admitted by release_build.stable."""
    state = source["state"]
    rule = rule_for(
        {
            "repo": repo.github_repo,
            "source": state["main_sha"],
            "version": state["version"],
            "reservation": reservation,
        }
    )
    if rule is None:
        return
    require(
        rule.ledger == ledger_head
        and rule.reservation == reservation
        and rule.version == state["version"]
        and rule.origin == digest(_canonical(source))
        and repo.publish_platforms == CPU
    )
    _, start, end = enrollment(state["main_sha"])
    require(start <= now < end)


def expectations(build, origin, profile, inventory, fields):
    rule = rule_for(build)
    ident = build["identity"]
    key, begin, expires = enrollment(build["source"])
    require(
        build["version"] == rule.version
        and build["reservation"] == rule.reservation
        and origin == rule.origin
        and profile == rule.harness
        and inventory["00"]["revision"] == build["source"]
        and type(ident["id"]) is int
        and ident["id"] > rule.excluded_run
        and ident["fleet"] != rule.excluded_controller
        and begin <= datetime.fromisoformat(ident["completed"]) < expires
        and set(build["facts"]) == {CPU}
    )
    path = Path(rule.traces)
    require(path.is_file() and not path.is_symlink())
    raw = path.read_bytes()
    require(digest(raw) == rule.reference)
    traces = json.loads(raw, object_pairs_hook=_unique)
    require(isinstance(traces, dict) and traces.keys() == inventory.keys())
    for case in traces.values():
        require(
            isinstance(case, dict)
            and set(case) == set(fields)
            and all(DIGEST.fullmatch(v) for v in case.values())
        )
    return traces, {
        "schema": 3,
        "mode": MODE,
        "reference": rule.reference,
        "engine": rule.engine,
        "expires": expires.isoformat(),
        "verifier": digest(key.encode()),
        "transition": digest(_canonical(vars(rule))),
        "monitor": dict.fromkeys(("matrix", "supplement")),
        "observed": dict.fromkeys(("matrix", "supplement")),
        "models": dict.fromkeys(
            ("live", "delayed", "outage", "wrong_width", "retrieval", "receipt")
        ),
        "restoration": dict.fromkeys(
            ("multi_source", "writers", "mcp", "integrity", "receipt")
        ),
        "results": dict.fromkeys(("bridge", "custom_owner", "transaction")),
    }


def validate_results(host, build, when, now):
    """Check normalized records, not just three opaque receipt strings."""
    origin = datetime.fromisoformat(build["identity"]["completed"]).timestamp()
    intervals = []
    for phase in ("matrix", "supplement"):
        record = host["observed"][phase]
        require(
            isinstance(record, dict)
            and set(record)
            == {
                "start",
                "end",
                "samples",
                "max_gap",
                "run",
                "attempt",
                "controller",
                "build",
            }
        )
        require(
            all(
                type(record[k]) is int
                for k in ("start", "end", "samples", "max_gap", "run", "attempt")
            )
        )
        require(
            record["attempt"] == 1
            and record["controller"] == host["controller"]
            and record["run"] > build["identity"]["id"]
            and record["build"] == digest(_canonical(build))
        )
        require(
            origin <= record["start"] < record["end"] <= when.timestamp()
            and now.timestamp() - record["start"] <= 72 * 3600
            and 1 <= record["max_gap"] <= 5
            and record["samples"] > 10
            and (record["samples"] - 1) * record["max_gap"]
            >= record["end"] - record["start"]
        )
        intervals.append(record)
    matrix, supp = intervals
    require(matrix["run"] != supp["run"])
    for case in host["cases"].values():
        for launch in case["launches"].values():
            require(
                matrix["start"] <= launch["start"] <= launch["end"] <= matrix["end"]
            )
    expected = {
        "bridge": {
            "port": 43100,
            "anonymous": 401,
            "conflict": True,
            "reads": 18,
            "tls": True,
            "scoped": True,
        },
        "custom_owner": {
            "uid": 1317,
            "gid": 1428,
            "service_uid": 99,
            "service_gid": 100,
            "read_only": True,
            "retained": True,
            "edited": True,
            "denied": True,
            "quiescent": True,
            "automation_off": True,
            "verified_mounts": True,
        },
        "transaction": {
            "active": True,
            "committed": True,
            "pending": False,
            "clean": True,
            "control": True,
            "restarted": True,
            "recreated": True,
        },
    }
    duration = 0
    session = None
    for test, fields in expected.items():
        row = host["results"][test]
        require(
            isinstance(row, dict)
            and digest(_canonical(row)) == host["supplement"][test]
        )
        data = dict(row)
        stamp = data.pop("session_hash")
        require(
            re.fullmatch("[0-9a-f]{64}", stamp)
            and (session is None or session == stamp)
        )
        session = stamp
        require(
            data.pop("image") == host["config"]
            and data.pop("test") == test
            and data.pop("build") == supp["build"]
            and data.pop("run") == supp["run"]
        )
        if test == "bridge":
            overlap = data.pop("overlap")
            require(type(overlap) is int and 1 <= overlap <= 6)
        if test != "custom_owner":
            metric, limit = (
                ("ready_ms", 130001) if test == "bridge" else ("stop_ms", 90000)
            )
            times = data.pop(metric)
            require(
                isinstance(times, list)
                and len(times) == 3
                and all(type(v) is int and 0 < v < limit for v in times)
            )
            duration += sum(times)
        require(_canonical(data) == _canonical(fields))
    require(duration <= (supp["end"] - supp["start"] + 1) * 1000)
    for group in ("models", "restoration"):
        require(all(v == "passed" for k, v in host[group].items() if k != "receipt"))
    return [
        *host["monitor"].values(),
        host["models"]["receipt"],
        host["restoration"]["receipt"],
    ]


def import_records(form, folder):
    """Import two monitored lab runs. No signing, upgrading or setting pass flags."""
    host = form["docker_man"]
    require(
        host["mode"] == MODE
        and host["schema"] == 3
        and host["receipt"] is None
        and host["signature"] is None
    )
    require(
        all(
            v is None
            for group in ("results", "monitor", "observed", "supplement")
            for v in host[group].values()
        )
    )
    results, receipts, monitors, observed = {}, {}, {}, {}

    def document(name):
        return json.loads((folder / name).read_bytes(), object_pairs_hook=_unique)

    for phase in ("matrix", "supplement"):
        identity = document(phase + ".json")
        require(
            set(identity) == {"controller", "build", "run", "attempt"}
            and identity["controller"] == host["controller"]
            and identity["build"] == form["evidence"]
        )
        raw = (folder / (phase + ".telemetry")).read_bytes()
        lines = raw.splitlines()
        require(
            len(lines) > 10
            and all(re.fullmatch(rb"[0-9]{1,12}( [0-9]{1,12}){3}", s) for s in lines)
        )
        rows = [list(map(int, line.split())) for line in lines]
        require(
            all(
                d > 2097152 and a > 1572864 and 0 < m < 9 * 2**30 for _, d, a, m in rows
            )
        )
        gaps = [b[0] - a[0] for a, b in itertools.pairwise(rows)]
        require(min(gaps) >= 0 and max(gaps) <= 5)
        observed[phase] = dict(
            identity,
            start=rows[0][0],
            end=rows[-1][0],
            samples=len(rows),
            max_gap=max(gaps),
        )
        monitors[phase] = digest(raw)
    for test in host["results"]:
        row = document(test + ".json")
        require(
            row.get("build") == form["evidence"]
            and row.get("run") == observed["supplement"]["run"]
            and row.get("image") == host["config"]
            and row.get("test") == test
        )
        results[test] = row
        receipts[test] = digest(_canonical(row))
    return {
        **form,
        "docker_man": {
            **host,
            "monitor": monitors,
            "observed": observed,
            "results": results,
            "supplement": receipts,
        },
    }
