"""Read-only GBrain qualification on Fleet main. Never changes release admission."""

import argparse
import itertools
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

from aio_fleet import dind_policy as policy
from aio_fleet import dind_profile, release_build, release_gate
from aio_fleet import docker_manager as dm
from aio_fleet import hosted_receipts as hosted
from aio_fleet.archive_audit import checked_zip
from aio_fleet.evidence_store import EvidenceStore, _canonical
from aio_fleet.field_evidence import inspect_run
from aio_fleet.manifest import load_manifest
from aio_fleet.promotion import Hold
from aio_fleet.public_release import DIGEST
from aio_fleet.qualified_transfer import digest
from aio_fleet.release_chain import tip
from aio_fleet.release_ledger import Ledger
from aio_fleet.release_owner import REPOSITORY
from aio_fleet.sealed_transfer import _unique

ROOT = Path("infra/dind-gbrain")
WORKFLOW = ".github/workflows/dind-qualification.yml"
STEPS = (
    "Install hash-pinned runtime only",
    "Verify reserved candidate",
    "Prepare immutable inputs",
    "Isolated lifecycle and cleanup",
    "Retain sanitized results",
)
PHASES = ("matrix", "supplement", "models", "history", "workload", "continuity")
GROUPS = {"matrix": PHASES[:1], "checks": PHASES[1:]}
REFERENCE = policy.RULES[policy.SOURCE]
APP = "gbrain-aio"
XML = APP + ".xml"


def parse(raw):
    return json.loads(raw, object_pairs_hook=_unique)


def check(ok, subject):
    if not ok:
        raise Hold("Unverified DinD evidence for " + subject)


def live(store, key, run, fleet):
    repo = load_manifest(Path("fleet.yml")).repo(APP)
    ledger = Ledger(repo)
    state = release_build.stable(repo, key, ledger)
    source = ledger.data["active"]["records"]["source"]
    check(
        release_build.policy()["channels"][APP]["route"] == "sealed"
        and repo.publish_platforms == policy.CPU
        and fleet == tip(REPOSITORY),
        "channel",
    )
    build, _ = inspect_run(store, repo, source, key, hosted.positive(run), fleet)
    check(
        build["identity"]["fleet"] == fleet
        and build["reservation"] == key
        and state == release_build.stable(repo, key, ledger)
        and fleet == tip(REPOSITORY),
        "source",
    )
    return build, source, ledger.head


def config_bytes(store, build):
    pin = build["facts"][policy.CPU]["config"]
    check(DIGEST.fullmatch(pin), "config")
    raw = (store.root / "objects" / pin[7:]).read_bytes()
    check(digest(raw) == pin, "config")
    return raw


def fetch(path, sha):
    check(re.fullmatch("[a-f0-9]{64}", sha), "public input")
    with urllib.request.urlopen(
        "https://raw.githubusercontent.com/" + path, timeout=45
    ) as response:
        data = response.read(524289)
    check(len(data) <= 524288 and digest(data)[7:] == sha, "public input")
    return data


def fixtures(build, source, root, read=fetch):
    profile, rows = dm.profile()
    check(
        profile == REFERENCE.harness and rows["00"]["revision"] == policy.SOURCE,
        "baseline",
    )
    inputs = root / "inputs"
    inputs.mkdir()
    baseline = read(f"{policy.APP}/{policy.SOURCE}/{XML}", rows["00"]["source"])
    xml = read(
        f"{policy.APP}/{build['source']}/{XML}",
        source["state"]["release_pr"]["files"][XML],
    )
    material = dind_profile.material(build, baseline, xml)
    kit = root / "kit"
    kit.mkdir()
    for name, data in material.items():
        (kit / name).write_bytes(data)
    (inputs / "00.xml").write_bytes(xml)
    for key, row in rows.items():
        if key != "00":
            (inputs / (key + ".xml")).write_bytes(
                read(f"wgross19/awesome-unraid/{row['revision']}/{XML}", row["source"])
            )
    for name, sha in {
        "Helpers.php": "a6f4529e40767e574fc23a868cf343ff0f98fd5aa5432265283c328178c715c2",
        "CreateDocker.php": "2d1f0807d8b60d40fa4b3ed2c26fb4302947ca69b09d70c0f07327f90a295da0",
    }.items():
        (inputs / name).write_bytes(
            read(
                "unraid/webgui/7.4.1/emhttp/plugins/dynamix.docker.manager/include/"
                + name,
                sha,
            )
        )
    return dm.pin({k: digest(v) for k, v in material.items()})


def candidate(build):
    name = f"candidate-{build['build_run']}-1-gbrain-aio-amd64"
    row = build["identity"]["artifacts"][name]
    check(build["artifacts"][name] == [row["digest"], row["size"]], "archive")
    return row


def direct_seed(tag, pin, build):
    check(
        re.fullmatch(r"v0[.]60[.][0-9]{1,6}[.]0-aio[.][1-9][0-9]{0,5}", tag)
        and DIGEST.fullmatch(pin)
        and tag != build["version"]
        and pin != build["platforms"][policy.CPU],
        "upgrade pair",
    )
    if tag == "v0.60.890.0-aio.1":
        check(
            pin
            == "sha256:5c2baaf7ede3f0cd1621b5a812ec1f043eb8bb066fd96abf3c4c98224c7291d8",
            "historical seed",
        )
    return f"{tag} {pin}\n"


def predecessors(source, build):
    """The pinned .890 seed additionally has its own schema-362 history trial. Never guess an upgrade edge."""
    versions = source["versions"]
    history = source["history"]
    check(
        len(versions) == len(set(versions)) == 2
        and versions[0] == source["floor"]
        and set(versions) == set(history)
        and build["version"] not in history,
        "history",
    )
    pairs = []
    pins = {build["platforms"][policy.CPU]}
    for tag in versions:
        row = history[tag]
        check(set(row) == {policy.CPU}, "predecessor")
        pin = row[policy.CPU]
        check(pin not in pins, "manifest")
        pins.add(pin)
        pairs.append(direct_seed(tag, pin, build))
    check(pairs, "direct upgrade")
    return "".join(pairs)


def render(root, phase, build, raw, seeds=None):
    """Only typed values enter scripts. No workflow input is a command or path."""
    check(phase in PHASES, "phase")
    facts = build["facts"][policy.CPU]
    version = re.fullmatch(
        r"v0\.60\.([0-9]{1,6})\.0-aio\.[1-9][0-9]{0,5}", build["version"]
    )
    check(
        version
        and digest(raw) == facts["config"]
        and build["repo"] == policy.APP
        and facts["subject"] == build["platforms"][policy.CPU]
        and facts["revision"] == build["source"]
        and facts["fleet_revision"] == build["identity"]["fleet"]
        and facts["fleet_run"]
        == build["build_run"]
        == str(hosted.positive(build["identity"]["id"]))
        and facts["attempt"] == "1"
        and build["identity"]["attempt"] == 1
        and re.fullmatch("[a-f0-9]{40}", build["source"]),
        "build",
    )
    layers = parse(raw)["rootfs"]["diff_ids"]
    check(
        isinstance(layers, list)
        and layers
        and all(DIGEST.fullmatch(x) for x in layers),
        "layers",
    )
    pins = {
        "CONFIG": facts["config"],
        "SUBJECT": facts["subject"],
        "INDEX": facts["index"],
        "TAR": "sha256:" + facts["archive_sha256"],
        "ZIP": candidate(build)["digest"],
        "ORDERED": digest(("\n".join(layers) + "\n").encode()),
        "LAYERS": dm.pin({"layers": layers}),
        "BUILD": dm.pin(build),
    }
    check(all(DIGEST.fullmatch(v) for v in pins.values()), "pins")
    values = {k: v[7:] for k, v in pins.items()}
    values.update(PHASE=phase, PATCH=version[1], RUN=build["build_run"])
    tools = root / "tools"
    tools.mkdir()
    folders = ["common", phase]
    if phase == "continuity":
        check(seeds, "predecessors")
        (tools / "predecessors").write_text(seeds)
        folders.extend(["app", "workload"])
    if phase == "models":
        # Render the reviewed startup manifest before the provider consumes it.
        folders.insert(1, "app")
    elif phase in ("history", "workload"):
        folders.append("app")
    if phase in ("history", "models"):
        folders.append("weights")
    for folder in folders:
        for path in (ROOT / folder).iterdir():
            if (
                phase == "continuity"
                and folder == "workload"
                and path.name not in ("workload.py", "workload.sh", "fixture.js")
            ):
                continue
            check(path.is_file() and not path.is_symlink(), phase)
            data = path.read_text()
            if phase == "models" and path.name == "provider.mjs":
                rows = (tools / "wrappers").read_text().splitlines()
                schema = "/usr/local/lib/gbrain_schema.py"
                matches = [row for row in rows if schema in row.split()]
                check(
                    len(matches) == 1
                    and re.fullmatch(r"[a-f0-9]{64}  " + re.escape(schema), matches[0])
                    and data.count("@SCHEMA@") == 1,
                    "provider schema pin",
                )
                data = data.replace("@SCHEMA@", matches[0][:64])
            for key, value in values.items():
                data = data.replace("@" + key + "@", value)
            check(not re.search("@[A-Z]+@", data.replace("@SESSION@", "")), phase)
            with (tools / path.name).open("x") as stream:
                stream.write(data)
    ref = Path(REFERENCE.traces).read_bytes()
    check(digest(ref) == REFERENCE.reference, "traces")
    (root / "reference.json").write_bytes(ref)
    (root / "expected").write_text(
        f"{facts['config']} {build['source']} {build['version']} {values['ORDERED']}\n"
    )
    return dm.pin({p.name: digest(p.read_bytes()) for p in tools.iterdir()})


def identity(root, phase, run, build, source, ledger, raw, kit):
    return {
        "phase": phase,
        "controller": build["identity"]["fleet"],
        "run": run,
        "attempt": 1,
        "build": dm.pin(build),
        "source": dm.pin(source),
        "ledger": ledger,
        "kit": kit,
        "tools": render(
            root,
            phase,
            build,
            raw,
            predecessors(source, build) if phase == "continuity" else None,
        ),
        "worker": digest((ROOT / "worker.sh").read_bytes()),
    }


def stage_inputs(root, store, build, source, head):
    row = candidate(build)
    os.link(store.verify(row["digest"], row["size"]), root / "candidate.zip")
    (root / "config").write_bytes(config_bytes(store, build))
    (root / "input").write_bytes(
        _canonical({"build": build, "source": source, "head": head})
    )


def staged_inputs(root):
    data = parse((root / "input").read_bytes())
    check(
        isinstance(data, dict) and set(data) == {"build", "source", "head"},
        "staged inputs",
    )
    return data["build"], data["source"], data["head"]


def worker(stage, env):
    root = Path(env["RUNNER_TEMP"]) / "lab"
    phase, fleet = env["PHASE"], env["GITHUB_SHA"]
    run = hosted.positive(int(env["GITHUB_RUN_ID"]))
    build_run = hosted.positive(int(env["BUILD_RUN"]))
    check(
        phase in PHASES
        and env["GITHUB_EVENT_NAME"] == "workflow_dispatch"
        and env["GITHUB_ACTOR"] == env["GITHUB_TRIGGERING_ACTOR"] == "wgross19"
        and env["GITHUB_REPOSITORY_ID"] == str(hosted.FLEET_ID)
        and env["GITHUB_ACTOR_ID"] == str(hosted.OWNER)
        and env["GITHUB_REF_PROTECTED"] == "true"
        and env["RUNNER_ENVIRONMENT"] == "github-hosted"
        and str(build_run) == env["BUILD_RUN"]
        and run > build_run
        and env["GITHUB_RUN_ATTEMPT"] == "1"
        and env["GITHUB_REPOSITORY"] == REPOSITORY
        and env["GITHUB_REF"] == "refs/heads/main"
        and env["GITHUB_WORKFLOW_REF"] == f"{REPOSITORY}/{WORKFLOW}@refs/heads/main",
        "worker",
    )
    release_gate.check_root()
    if stage == "read":
        root.mkdir(mode=0o700)
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            store = EvidenceStore(Path(tmp) / "objects")
            build, source, head = live(store, env["RESERVATION"], build_run, fleet)
            stage_inputs(root, store, build, source, head)
    else:
        check(
            not env.get("GH_TOKEN") and not env.get("GITHUB_TOKEN"),
            "offline credentials",
        )
        build, source, head = staged_inputs(root)
        kit = fixtures(build, source, root)
        ident = identity(
            root, phase, run, build, source, head, (root / "config").read_bytes(), kit
        )
        (root / "identity.json").write_bytes(_canonical(ident))


def observe(run, fleet, phases, get):
    jobs = {phase: ("ubuntu-24.04", STEPS) for phase in phases}
    pins = {f"dind-{run}-1-{phase}": 4 * 1024**2 for phase in phases}
    return hosted.observe(run, WORKFLOW, fleet, jobs, pins, get)


def telemetry(raw):
    lines = raw.splitlines()
    policy.require(
        len(lines) > 10
        and all(re.fullmatch(rb"[0-9]{1,12}( [0-9]{1,12}){3}", s) for s in lines)
    )
    rows = [list(map(int, line.split())) for line in lines]
    policy.require(
        all(d > 2097152 and a > 1572864 and 0 < m < 9 * 2**30 for _, d, a, m in rows)
    )
    gaps = [b[0] - a[0] for a, b in itertools.pairwise(rows)]
    policy.require(min(gaps) >= 0 and max(gaps) <= 5)
    return {
        "start": rows[0][0],
        "end": rows[-1][0],
        "samples": len(rows),
        "max_gap": max(gaps),
    }


def verify_archive(path, row, root, expected, job, completed, now):
    phase = expected["phase"]
    names = {
        "matrix": ["observations.json"],
        "supplement": ["bridge.json", "transaction.json", "custom_owner.json"],
    }.get(phase, ["outcome.json"])
    files = ["identity.json", "telemetry", *names]
    check(path.stat().st_size == row["size"], phase)
    with checked_zip(path, row["digest"], dict.fromkeys(files, 1024**2)) as archive:
        for name in files:
            (root / name).write_bytes(archive.read(name))
    check((root / "identity.json").read_bytes() == _canonical(expected), phase)
    times = telemetry((root / "telemetry").read_bytes())
    check(
        completed
        <= datetime.fromisoformat(job["started_at"])
        <= datetime.fromtimestamp(times["start"], UTC)
        < datetime.fromtimestamp(times["end"], UTC)
        <= datetime.fromisoformat(job["completed_at"])
        <= now
        and now.timestamp() - times["start"] <= 72 * 3600,
        phase,
    )
    # Re-run only reviewed controller scripts. ZIPs may supply data files only.
    script = {
        "matrix": ["tools/verify.py", "observations.json", "telemetry"],
        "supplement": ["tools/review.py"],
    }.get(phase, ["tools/sanitize.py"])
    subprocess.run(
        [sys.executable, "-IB", *script],
        cwd=root,
        check=True,
        timeout=30,
        env={"GITHUB_RUN_ID": str(expected["run"])},
    )
    result = {name: parse((root / name).read_bytes()) for name in names}
    if phase == "matrix":
        for case in result["observations.json"]["cases"].values():
            for launch in case["launches"].values():
                check(
                    times["start"] <= launch["start"] <= launch["end"] <= times["end"],
                    phase,
                )
    return {"observation": result, "monitor": times, "identity": expected}


def collect(
    store,
    build,
    source,
    head,
    runs,
    now,
    get=hosted.read,
    download=hosted.download,
    read=fetch,
):
    fleet = build["identity"]["fleet"]
    check(
        set(runs) == set(GROUPS)
        and len(set(runs.values())) == 2
        and min(runs.values()) > build["identity"]["id"],
        "run pair",
    )
    raw = config_bytes(store, build)
    receipts, results = {}, {}
    with tempfile.TemporaryDirectory() as tmp:
        kit = fixtures(build, source, Path(tmp), read)
        for group, phases in GROUPS.items():
            run = runs[group]
            receipt = observe(run, fleet, phases, get)
            rows = get(f"runs/{run}/attempts/1/jobs?per_page=100")["jobs"]
            jobs = {job["name"]: job for job in rows}
            check(
                len(rows) == len(phases)
                and {k: v["id"] for k, v in jobs.items()} == receipt["jobs"],
                group,
            )
            for phase in phases:
                root = Path(tmp) / phase
                root.mkdir()
                expected = identity(root, phase, run, build, source, head, raw, kit)
                row = receipt["artifacts"][f"dind-{run}-1-{phase}"]
                results[phase] = verify_archive(
                    download(store, row),
                    row,
                    root,
                    expected,
                    jobs[phase],
                    datetime.fromisoformat(build["identity"]["completed"]),
                    now,
                )
            check(receipt == observe(run, fleet, phases, get), group)
            receipts[group] = receipt
    return {
        "kind": "gbrain-dind-review-v1",
        "build": dm.pin(build),
        "index": build["index"],
        "source": dm.pin(source),
        "reservation": build["reservation"],
        "ledger": head,
        "receipts": receipts,
        "results": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="stage", required=True)
    for name in ("read", "prepare"):
        sub.add_parser(name)
    review = sub.add_parser("collect")
    review.add_argument("reservation")
    for key in ("build", "matrix", "checks"):
        review.add_argument(key, type=int)
    review.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.stage != "collect":
        worker(args.stage, os.environ)
        return
    fleet = tip(REPOSITORY)
    if subprocess.check_output(
        ["git", "rev-parse", "HEAD"], text=True
    ).strip() != fleet or subprocess.check_output(["git", "status", "--porcelain"]):
        raise SystemExit("Use a clean checkout of current Fleet main")
    with tempfile.TemporaryDirectory() as tmp:
        store = EvidenceStore(Path(tmp) / "evidence")
        build, source, head = live(store, args.reservation, args.build, fleet)
        report = collect(
            store,
            build,
            source,
            head,
            {"matrix": args.matrix, "checks": args.checks},
            datetime.now(UTC),
        )
        check(
            tip(REPOSITORY) == fleet
            and Ledger(load_manifest(Path("fleet.yml")).repo(APP)).head == head
            and tip(policy.APP) == build["source"],
            "final head",
        )
        with args.output.open("xb") as out:
            out.write(_canonical(report))
        print(
            "Six monitored jobs verified. Review only.", build["index"], dm.pin(report)
        )


if __name__ == "__main__":
    main()
