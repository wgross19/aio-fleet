"""Run fresh public pulls without credentials and authenticate the native jobs."""

import json
import os
import platform
import secrets
import sys
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from aio_fleet import baselines
from aio_fleet import release_readback as public
from aio_fleet.archive_audit import checked_zip
from aio_fleet.candidate_rehearsal import RUNNERS
from aio_fleet.evidence_store import EvidenceStore, _canonical
from aio_fleet.hosted_receipts import download, observe, positive
from aio_fleet.journal import transaction
from aio_fleet.manifest import load_manifest
from aio_fleet.promotion import Hold
from aio_fleet.qualified_transfer import digest
from aio_fleet.release_build import validate_resources
from aio_fleet.release_gate import SMOKE, gate
from aio_fleet.release_ledger import Ledger
from aio_fleet.sealed_transfer import _unique

PLAN = "Resolve released index from the protected ledger"
STEPS = (
    "Pull publicly by digest and exercise the native service",
    "Retain public pull observation",
)


def matrix(repo, item):
    public.validate(repo, item)
    rows = []
    for name in public.REGISTRIES:
        for key in sorted(item["platforms"]):
            arch = key.split("/")[1]
            rows.append({"registry": name, "arch": arch, "runner": RUNNERS[arch]})
    return {"include": rows}


def plan(app, key):
    if app == "trial" and not key:
        item = public.trial()
        repo = load_manifest(Path("fleet.yml")).repo(item["app"])
    else:
        doc, _, _ = gate(app, SMOKE, "read")
        repo = load_manifest(Path("fleet.yml")).repo(app)
        ledger = Ledger(repo)
        if not ledger.data or ledger.data.get("writer"):
            raise Hold("Wait for the protected publisher to stop")
        item = public.live(ledger, doc, key)
        if "smoke" in ledger.data["active"]["records"]:
            raise Hold("Public runtime evidence already bound")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as out:
        print("subject=" + _canonical(item).decode(), file=out)
        print("matrix=" + _canonical(matrix(repo, item)).decode(), file=out)


def historical(app, config):
    """Exercise an existing pre-controller image. No qualification authority."""
    name = "public-aio-" + secrets.token_hex(8)
    try:
        baselines.docker(
            "run",
            "-d",
            "--name",
            name,
            "--network",
            "none",
            "--memory",
            "2048m",
            "--memory-swap",
            "2048m",
            "--cpus",
            "2",
            *baselines.flags(app),
            config,
        )
        if baselines.docker("inspect", "-f", "{{.Image}}", name) != config:
            raise Hold("Wrong running image")
        first = baselines.sample(name, app)
        baselines.docker("restart", name)
        return [first, baselines.sample(name, app)]
    finally:
        baselines.docker("rm", "-fv", name)


def workload(app, config):
    # These imports are isolated to the unprivileged runtime job.
    from capacity import crawler, stateful

    rows = []
    with ExitStack() as stack:
        if app == "fastcrw-aio":
            crawler(config, stack, rows)
        else:
            stateful(app, config, stack, rows)
    validate_resources(app, config, rows)
    return rows


def pull(repo, item, name, arch):
    if (
        os.environ["RUNNER_ENVIRONMENT"] != "github-hosted"
        or os.environ["GITHUB_RUN_ATTEMPT"] != "1"
        or {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine()) != arch
        or any(
            os.getenv(k)
            for k in (
                "DOCKER_HOST",
                "DOCKER_CONTEXT",
                "GH_TOKEN",
                "GITHUB_TOKEN",
                "DOCKER_AUTH_CONFIG",
                "FLEET_DOCKERHUB_TOKEN",
                "AWS_ACCESS_KEY_ID",
            )
        )
    ):
        raise Hold("Require an isolated, native public worker")
    public.observe(repo, item, name)
    key = "linux/" + arch
    config = public.configuration(repo, item, name, key)
    ref = public.target(item, name) + "@" + item["platforms"][key]
    baselines.docker("pull", "--platform", key, ref, timeout=900)
    info = json.loads(
        baselines.docker("image", "inspect", ref), object_pairs_hook=_unique
    )
    if (
        len(info) != 1
        or info[0]["Id"] != config
        or info[0]["Os"] + "/" + info[0]["Architecture"] != key
    ):
        raise Hold("Pull did not yield the verified native configuration")
    execute = historical if item["reservation"] == "trial" else workload
    rows = execute(repo.name, config)
    public.observe(repo, item, name)
    return {
        "subject": transaction(item),
        "platform": key,
        "registry": name,
        "manifest": item["platforms"][key],
        "config": config,
        "workload": rows,
    }


def suffix(row):
    return row["registry"] + "-" + row["arch"]


def collect(repo, item, fleet, run, *, read=observe, fetch=download):
    """Verify the subject and content of every artifact, including its issuer."""
    if item["reservation"] == "trial":
        raise Hold("A historical trial cannot release an image")
    rows = matrix(repo, item)["include"]
    jobs = {"plan": ("ubuntu-24.04", (PLAN,))}
    artifacts = {}

    def name(row):
        return f"public-{positive(run)}-1-" + suffix(row)

    for row in rows:
        jobs["Public " + row["registry"] + " " + row["arch"]] = (row["runner"], STEPS)
        artifacts[name(row)] = 128 * 1024
    issuer = read(run, SMOKE, fleet, jobs, artifacts)
    receipts = {}
    with TemporaryDirectory() as folder:
        store = EvidenceStore(Path(folder) / "observations")
        for row in rows:
            pin = issuer["artifacts"][name(row)]
            path = fetch(store, pin)
            with checked_zip(
                path, pin["digest"], {"public.json": 128 * 1024}
            ) as archive:
                raw = archive.read("public.json")
                record = json.loads(raw, object_pairs_hook=_unique)
            key = "linux/" + row["arch"]
            config = public.configuration(repo, item, row["registry"], key)
            if raw != _canonical(record) or record != {
                "registry": row["registry"],
                "platform": key,
                "manifest": item["platforms"][key],
                "subject": transaction(item),
                "config": config,
                "workload": record["workload"],
            }:
                raise Hold("Public pull observation differs from the approved subject")
            validate_resources(repo.name, config, record["workload"])
            receipts[suffix(row)] = {"config": config, "record": digest(raw)}
    if read(run, SMOKE, fleet, jobs, artifacts) != issuer:
        raise Hold("Public smoke issuer changed")
    return {"subject": transaction(item), "run": issuer, "receipts": receipts}


if __name__ == "__main__":
    if sys.argv[1:] == ["plan"]:
        plan(os.environ["APP"], os.environ["RESERVATION"])
    elif sys.argv[1:] == ["pull"]:
        item = json.loads(os.environ["RELEASE_SUBJECT"], object_pairs_hook=_unique)
        repo = load_manifest(Path("fleet.yml")).repo(item["app"])
        with TemporaryDirectory() as path:
            os.environ["DOCKER_CONFIG"] = path
            result = pull(repo, item, os.environ["REGISTRY"], os.environ["ARCH"])
        with (Path(os.environ["RUNNER_TEMP"]) / "public.json").open("xb") as f:
            f.write(_canonical(result))
        print(
            "Public pull verified",
            result["registry"],
            result["platform"],
            result["manifest"],
            result["config"],
        )
    else:
        raise Hold("Unexpected public test stage")
