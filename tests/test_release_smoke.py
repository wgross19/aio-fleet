import json
import platform
import re
import zipfile
from copy import deepcopy
from pathlib import Path

import pytest
import yaml
from test_production_publish import FLEET, fixture, setup_authority
from test_public_release import complete
from test_release_build import metrics

from aio_fleet import release_dispatch as dispatch
from aio_fleet import release_readback as public
from aio_fleet import release_smoke as smoke
from aio_fleet.evidence_store import _canonical
from aio_fleet.journal import transaction
from aio_fleet.promotion import Hold, immutable_tags
from aio_fleet.qualified_transfer import digest
from aio_fleet.release_ledger import Ledger

CONFIG = "sha256:" + "4" * 64


def test_runtime_has_no_write_role_or_secrets():
    raw = Path(smoke.SMOKE).read_text()
    doc = yaml.safe_load(raw)
    assert set(doc[True]) == {"pull_request", "workflow_dispatch"}
    assert doc[True]["workflow_dispatch"]["inputs"]["app"]["default"] == "trial"
    assert doc["permissions"] == {"actions": "read", "contents": "read"}
    assert set(doc["jobs"]) == {"plan", "pull"}
    assert doc["jobs"]["plan"]["steps"][-1]["name"] == smoke.PLAN
    pull = doc["jobs"]["pull"]
    assert pull["permissions"] == {"contents": "read"}
    assert pull["needs"] == "plan" and "GH_TOKEN" not in str(pull)
    assert tuple(step["name"] for step in pull["steps"][-2:]) == smoke.STEPS
    for job in doc["jobs"].values():
        assert job["steps"][0]["with"] == {"persist-credentials": False}
        assert "--require-hashes" in job["steps"][2]["run"]
        assert all("if" not in step for step in job["steps"])
        assert all(
            re.fullmatch("[^@]+@[a-f0-9]{40}", step["uses"])
            for step in job["steps"]
            if "uses" in step
        )
    assert all(
        forbidden not in raw
        for forbidden in (
            "environment:",
            "secrets.",
            "write",
            "id-token",
            "packages:",
            "login-action",
            "docker build",
            "actions/cache",
        )
    )


def sample(app="fastcrw-aio", *, dual=False):
    repo, state = complete(app, dual=dual)
    return repo, {
        "app": app,
        "version": state["version"],
        "source": state["main_sha"],
        "index": "sha256:" + "f" * 64,
        "platforms": state["candidate"],
        "reservation": "a" * 64,
        "tags": [*immutable_tags(state), "latest"],
    }


def distributed(tmp_path, monkeypatch):
    f = fixture(tmp_path, monkeypatch)
    setup_authority(monkeypatch, f)
    active = deepcopy(f.ledger.data["active"])
    op = {"custody": f.row, "index": f.index, "state": f.state}
    destinations = dict.fromkeys(public.REGISTRIES, f.state["candidate"])
    active["records"].update(
        build=op,
        evidence=f.row,
        distribution={"index": f.index, "destinations": destinations},
    )
    tags = list(immutable_tags(f.state))
    active["image"] = {
        "index": f.index,
        "source": f.state["main_sha"],
        "previous": f.source["previous"],
        "platforms": f.state["candidate"],
        "tags": tags,
    }
    active["verified"] = sorted(
        r + "/" + t for t in tags + ["latest"] for r in public.REGISTRIES
    )
    f.ledger._save({**f.ledger.data, "active": active})
    f.ledger = Ledger(f.repo)
    f.item = public.subject(f.ledger, f.config, f.key)
    return f


def test_public_ledger_bindings_and_live_recheck(tmp_path, monkeypatch):
    f = distributed(tmp_path, monkeypatch)
    observed = []
    monkeypatch.setattr(
        public, "observe", lambda repo, item, name: observed.append(name)
    )
    initial = deepcopy(f.ledger.data["active"])
    for path, value in [
        (("image", "source"), "1" * 40),
        (("verified", 0), "other/latest"),
        (("records", "evidence", "objects"), 80),
        (("records", "distribution", "index"), "changed"),
        (("image", "previous", "ghcr"), "changed"),
        (("records", "build", "state", "release_notes"), False),
        (("records", "distribution", "destinations", "ghcr"), {}),
    ]:
        active = f.ledger.data["active"] = deepcopy(initial)
        for k in path[:-1]:
            active = active[k]
        active[path[-1]] = value
        with pytest.raises(Hold):
            public.distributed(f.ledger, f.config, f.key)
    f.ledger.data["active"] = initial
    record = {
        "subject": transaction(f.item),
        "run": {"id": 67},
        "receipts": {"dockerhub-amd64": {}, "ghcr-amd64": {}},
    }
    req = dispatch.Request(f.repo.name, "verify-smoke", f.key, "", None, None, None, 67)
    monkeypatch.setattr(smoke, "collect", lambda *args: record)
    pin = dispatch.preflight(f.ledger, f.config, FLEET, req)
    assert dispatch.bind_public(f.ledger, f.config, FLEET, f.run, req, pin).endswith(
        f.index
    )
    assert Ledger(f.repo).data["active"]["records"]["smoke"] == record
    assert observed == list(public.REGISTRIES) * 3
    with pytest.raises(Hold, match="already"):
        dispatch.preflight(f.ledger, f.config, FLEET, req)


@pytest.mark.parametrize(
    "fault", ["", "tags", "host", "trial", "changed", "index", "platform"]
)
def test_require_exact_tag_set(fault):
    repo, item = sample()
    raw = _canonical(
        {
            "schemaVersion": 2,
            "manifests": [
                {
                    "platform": {"os": "linux", "architecture": "amd64"},
                    "digest": item["platforms"]["linux/amd64"],
                }
            ],
        }
    )
    item["index"] = digest(raw)
    if fault == "tags":
        item["tags"].pop()
    if fault == "trial":
        item["reservation"] = "trial"
    if fault == "index":
        item["index"] = CONFIG
    if fault == "platform":
        item["platforms"]["linux/arm64"] = CONFIG
    reads = []

    class Reader:
        def __init__(self, app):
            assert app == repo.name

        def read(self, ref):
            reads.append(ref)
            return raw if fault != "changed" or len(reads) != 4 else b"wrong"

    def check():
        for reg in ("unknown",) if fault == "host" else public.REGISTRIES:
            public.observe(repo, item, reg, reader=Reader)

    if fault:
        with pytest.raises(Hold):
            check()
    else:
        check()
        assert reads == [
            image + ":" + tag
            for image in ("docker.io/dub19/fastcrw-aio", "ghcr.io/wgross19/fastcrw-aio")
            for tag in item["tags"]
        ]


@pytest.mark.parametrize(
    "fault", ["", "digest", "size", "hash", "source", "version", "platform"]
)
def test_payload_matches_qualified_manifest(fault):
    repo, item = sample()
    labels = {
        "org.opencontainers.image.revision": item["source"],
        "org.opencontainers.image.version": item["version"],
    }
    if fault in ("source", "version"):
        labels[
            "org.opencontainers.image."
            + ("revision" if fault == "source" else "version")
        ] = "other"
    cfg = _canonical(
        {
            "os": "linux",
            "architecture": "arm64" if fault == "platform" else "amd64",
            "config": {"Labels": labels},
        }
    )
    raw = _canonical(
        {
            "schemaVersion": 2,
            "config": {
                "digest": CONFIG if fault == "hash" else digest(cfg),
                "size": len(cfg) + int(fault == "size"),
            },
        }
    )
    item["platforms"]["linux/amd64"] = CONFIG if fault == "digest" else digest(raw)

    def reader(app, name):
        assert name == "ghcr.io/wgross19/" + app
        return lambda kind, key: raw if kind == "manifests" else cfg

    def check():
        return public.configuration(repo, item, "ghcr", "linux/amd64", reader=reader)

    if fault:
        with pytest.raises(Hold):
            check()
    else:
        assert check() == digest(cfg)


@pytest.mark.parametrize("fault", ["", "runner", "token", "arch", "id", "workload"])
def test_no_authenticated_or_emulated_pull(monkeypatch, fault):
    repo, item = sample()
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv(
        "RUNNER_ENVIRONMENT", "self-hosted" if fault == "runner" else "github-hosted"
    )
    for var in (
        "AWS_ACCESS_KEY_ID",
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "DOCKER_HOST",
        "DOCKER_CONTEXT",
        "FLEET_DOCKERHUB_TOKEN",
        "DOCKER_AUTH_CONFIG",
    ):
        monkeypatch.delenv(var, raising=False)
    if fault == "token":
        monkeypatch.setenv("GITHUB_TOKEN", "not-permitted")
    monkeypatch.setattr(
        platform, "machine", lambda: "aarch64" if fault == "arch" else "x86_64"
    )
    monkeypatch.setattr(public, "observe", lambda *args: None)
    monkeypatch.setattr(public, "configuration", lambda *args: CONFIG)
    seen = []

    def docker(*args, **kwargs):
        seen.append(args)
        if args[0] == "image":
            return json.dumps(
                [
                    {
                        "Id": CONFIG if fault != "id" else "other",
                        "Os": "linux",
                        "Architecture": "amd64",
                    }
                ]
            )

    monkeypatch.setattr(smoke.baselines, "docker", docker)

    def exercise(*args):
        assert args == (repo.name, CONFIG)
        if fault == "workload":
            raise Hold("workload failure")
        return metrics(*args)

    monkeypatch.setattr(smoke, "workload", exercise)

    def execute():
        return smoke.pull(repo, item, "ghcr", "amd64")

    if fault:
        with pytest.raises(Hold):
            execute()
    else:
        assert execute()["config"] == CONFIG
        assert seen[0] == (
            "pull",
            "--platform",
            "linux/amd64",
            "ghcr.io/wgross19/fastcrw-aio@" + item["platforms"]["linux/amd64"],
        )


@pytest.mark.parametrize("app", ["fastcrw-aio", "gbrain-aio", "honcho-aio"])
@pytest.mark.parametrize(
    "fault", ["", "registry", "id", "subject", "skip", "issuer", "config", "zip"]
)
@pytest.mark.parametrize("dual", [False, True])
def test_public_artifact_set(tmp_path, monkeypatch, app, fault, dual):
    repo, item = sample(app, dual=dual and app != "fastcrw-aio")
    monkeypatch.setattr(public, "configuration", lambda *a: CONFIG)
    pins = {}
    paths = {}
    for i, row in enumerate(smoke.matrix(repo, item)["include"]):
        key = "linux/" + row["arch"]
        name = "public-67-1-" + smoke.suffix(row)
        report = {
            "subject": transaction(item),
            "platform": key,
            "registry": row["registry"],
            "manifest": item["platforms"][key],
            "config": CONFIG,
            "workload": metrics(app, CONFIG),
        }
        if i == 1:
            if fault == "skip":
                report["workload"].pop()
            if fault == "id":
                report["manifest"] = CONFIG
            if fault in ("config", "registry", "subject"):
                report[fault] = "changed"
        path = tmp_path / (name + ".zip")
        with zipfile.ZipFile(path, "w") as zip:
            zip.writestr("public.json", _canonical(report))
        paths[i] = path
        pins[name] = {
            "id": i,
            "digest": digest(path.read_bytes()) if fault != "zip" else CONFIG,
        }
    calls = []

    def read(run, path, fleet, jobs, artifacts):
        assert run == 67 and path == smoke.SMOKE and fleet == FLEET
        assert len(jobs) == 1 + 2 * len(item["platforms"]) and set(artifacts) == set(
            pins
        )
        assert jobs["Public ghcr amd64"] == ("ubuntu-24.04", smoke.STEPS)
        assert jobs["Public dockerhub amd64"] == ("ubuntu-24.04", smoke.STEPS)
        if dual and app != "fastcrw-aio":
            assert jobs["Public dockerhub arm64"] == ("ubuntu-24.04-arm", smoke.STEPS)
        else:
            assert not any("arm64" in job for job in jobs)
        calls.append(run)
        return {
            "id": run,
            "artifacts": pins,
            "change": fault == "issuer" and len(calls) == 2,
        }

    def exercise():
        return smoke.collect(
            repo, item, FLEET, 67, read=read, fetch=lambda _, pin: paths[pin["id"]]
        )

    if fault:
        with pytest.raises(Hold):
            exercise()
    else:
        result = exercise()
        assert len(result["receipts"]) == len(pins)
        assert result["subject"] == transaction(item)


def test_historical_fixture_cannot_be_accepted():
    repo, _ = sample()
    item = public.trial()
    assert len(smoke.matrix(repo, item)["include"]) == 2
    with pytest.raises(Hold, match="historical"):
        smoke.collect(repo, item, FLEET, 67)
