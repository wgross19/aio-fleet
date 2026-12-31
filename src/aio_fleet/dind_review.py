"""Reconcile five lab archives with Actions and explicit reviewed outcomes. No writes to GitHub."""

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from aio_fleet import dind_policy as policy
from aio_fleet import docker_manager as dm
from aio_fleet import field_evidence as field
from aio_fleet import hosted_receipts as hosted
from aio_fleet.archive_audit import checked_zip
from aio_fleet.evidence_store import _canonical
from aio_fleet.manifest import load_manifest
from aio_fleet.promotion import Hold
from aio_fleet.public_release import SHA
from aio_fleet.sealed_transfer import _unique

PHASES = ("matrix", "supplement", "models", "history", "workload")


def parse(raw):
    return json.loads(raw, object_pairs_hook=_unique)


def check(value, phase):
    if not value:
        raise Hold("Unverified DinD evidence for " + phase)


def observe(phase, pin, path, build, measured, get):
    """The expected workflow commit comes from independent review, never the ZIP."""
    run = hosted.positive(pin["run"])
    commit = pin["commit"]
    root = f"runs/{run}"
    result = get(root)
    jobs = get(root + "/attempts/1/jobs?per_page=100")
    artifacts = get(root + "/artifacts?per_page=100")
    check(
        jobs["total_count"] == len(jobs["jobs"]) == 1
        and artifacts["total_count"] == len(artifacts["artifacts"]) == 1,
        phase,
    )
    job = jobs["jobs"][0]
    art = artifacts["artifacts"][0]
    src = art["workflow_run"]
    check(
        SHA.fullmatch(commit)
        and run > build["identity"]["id"]
        and result["id"] == job["run_id"] == src["id"] == run
        and result["event"] == "push"
        and result["path"] == pin["workflow"]
        and result["actor"]["id"] == result["triggering_actor"]["id"] == hosted.OWNER
        and result["repository"]["id"]
        == result["head_repository"]["id"]
        == src["repository_id"]
        == src["head_repository_id"]
        == hosted.FLEET_ID
        and result["head_sha"] == job["head_sha"] == src["head_sha"] == commit
        and result["run_attempt"] == job["run_attempt"] == 1
        and result["status"] == job["status"] == "completed"
        and result["conclusion"] == job["conclusion"] == "success"
        and job["name"] == phase
        and job["runner_group_name"] == "GitHub Actions"
        and job["labels"] == ["ubuntu-24.04"]
        and art["expired"] is False
        and art["size_in_bytes"] == path.stat().st_size
        and 0 < art["size_in_bytes"] <= 4 * 1024**2,
        phase,
    )
    required = [
        "Fetch immutable public inputs",
        "Read original first-attempt candidate",
        "Isolated lifecycle and cleanup",
        f"Retain only sanitized {phase} measurements",
    ]
    steps = job["steps"]
    check(
        all(s["status"] == "completed" and s["conclusion"] == "success" for s in steps)
        and [s["name"] for s in steps if s["name"] in required] == required,
        phase,
    )
    extra = {
        "matrix": ["observations.json"],
        "supplement": ["bridge.json", "transaction.json", "custom_owner.json"],
    }
    names = [phase + ".json", "telemetry", *extra.get(phase, ["outcome.json"])]
    with checked_zip(path, art["digest"], dict.fromkeys(names, 1024**2)) as archive:
        files = {k: archive.read(k) for k in names}
    ident = {
        "run": run,
        "attempt": 1,
        "controller": build["identity"]["fleet"],
        "build": dm.pin(build),
    }
    check(_canonical(parse(files[phase + ".json"])) == _canonical(ident), phase)
    times = policy.telemetry(files["telemetry"])
    check(
        datetime.fromisoformat(build["identity"]["completed"])
        <= datetime.fromisoformat(job["started_at"])
        <= datetime.fromtimestamp(times["start"], UTC)
        < datetime.fromtimestamp(times["end"], UTC)
        <= datetime.fromisoformat(job["completed_at"])
        <= measured,
        phase,
    )
    return files


def assemble(repo, source, build, config, review, folder, now, get=hosted.read):
    form = field.challenge(repo, source, build)
    check(form["docker_man"].get("mode") == policy.MODE, "packet")
    pins = review["jobs"]
    measured = datetime.fromisoformat(review["measured_at"])
    check(
        set(pins) == set(PHASES)
        and len({p["run"] for p in pins.values()}) == 5
        and review["evidence"] == form["evidence"]
        and measured.tzinfo
        and measured <= now,
        "jobs",
    )
    findings = {}
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        for phase in PHASES:
            files = observe(
                phase, pins[phase], folder / (phase + ".zip"), build, measured, get
            )
            if phase in ("matrix", "supplement"):
                for name, raw in files.items():
                    (
                        root / (phase + ".telemetry" if name == "telemetry" else name)
                    ).write_bytes(raw)
            else:
                findings[phase] = parse(files["outcome.json"])
        partial = dm.import_observations(
            form, (root / "observations.json").read_bytes(), config
        )
        doc = policy.import_records(partial, root)
    # Never infer a pass from a successful job or a measurement count.
    doc["measured_at"] = review["measured_at"]
    host = doc["docker_man"]
    for key in ("checks", "models", "restoration"):
        host[key] = review[key]
    row = doc["platforms"][policy.CPU]
    row["upgrades"] = review["upgrades"]
    row["stateful"] = review["stateful"]
    work = findings["workload"]["metrics"]
    check(
        work["final_records"] >= work["records"] and work["triple_overlap"] > 0,
        "workload",
    )
    row["workload"] = {
        k: review["workload_receipt"] if k == "receipt" else work[k]
        for k in row["workload"]
    }
    for phase in ("history", "models", "workload"):
        check(dm.pin(findings[phase]) == review["outcomes"][phase], phase)
    host["receipt"] = dm.pin(dm.aggregate(doc))
    field.measurements(
        repo,
        source,
        build,
        doc,
        now,
        {"review": "registry-publish", "evidence": dm.pin(doc)},
    )
    return doc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("packet", "review", "archives", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    repo = load_manifest(Path("fleet.yml")).repo("gbrain-aio")
    build = parse((args.packet / "identity.json").read_bytes())
    source = parse((args.packet / "source.json").read_bytes())
    config = build["facts"][policy.CPU]["config"]
    check(dm.DIGEST.fullmatch(config), "configuration")
    raw = (args.packet / "candidate" / "blobs" / "sha256" / config[7:]).read_bytes()
    doc = assemble(
        repo,
        source,
        build,
        raw,
        parse(args.review.read_bytes()),
        args.archives,
        datetime.now(UTC),
    )
    with args.output.open("xb") as stream:
        stream.write(_canonical(doc))
    print("Draft only. Requires protected review.", dm.pin(doc))


if __name__ == "__main__":
    main()
