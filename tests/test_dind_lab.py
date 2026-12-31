import ast
import subprocess
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from test_dind_profile import patch
from test_hosted_receipts import SHA, actions

from aio_fleet import dind_lab as lab
from aio_fleet.promotion import Hold


def candidate():
    build = patch()
    config = lab._canonical({"rootfs": {"diff_ids": [build["index"]]}})
    build["facts"][lab.policy.CPU].update(
        config=lab.digest(config),
        index=lab.digest(b"native"),
        archive_sha256="e" * 64,
        revision=build["source"],
        fleet_run="941",
        attempt="1",
        fleet_revision=build["identity"]["fleet"],
    )
    name = "candidate-941-1-gbrain-aio-amd64"
    build["identity"]["artifacts"] = {
        name: {"size": 8, "digest": lab.digest(b"original")}
    }
    build["artifacts"] = {name: [lab.digest(b"original"), 8]}
    return build, config


def source():
    tags = ["v0.60.893.0-aio.1", "v0.60.890.0-aio.1"]
    return {
        "versions": tags,
        "floor": tags[0],
        "history": {
            tags[0]: {lab.policy.CPU: lab.digest(b"previous")},
            tags[1]: {
                lab.policy.CPU: "sha256:5c2baaf7ede3f0cd1621b5a812ec1f043eb8bb066fd96abf3c4c98224c7291d8"
            },
        },
    }


def test_history_must_match_real_predecessors():
    build, _ = candidate()
    row = source()
    latest, legacy = row["versions"]
    expected = latest + " " + lab.digest(b"previous") + "\n"
    assert (
        lab.predecessors(row, build)
        == expected + legacy + " " + row["history"][legacy][lab.policy.CPU] + "\n"
    )
    row["history"][legacy][lab.policy.CPU] = lab.digest(b"unknown")
    with pytest.raises(Hold):
        lab.predecessors(row, build)
    other = "v0.60.892.0-aio.1"
    row["versions"][1] = other
    row["history"][other] = row["history"].pop(legacy)
    assert (
        lab.predecessors(row, build)
        == expected + other + " " + lab.digest(b"unknown") + "\n"
    )
    row["history"][other] = build["platforms"]
    with pytest.raises(Hold):
        lab.predecessors(row, build)
    del row["history"][other]
    with pytest.raises(Hold):
        lab.predecessors(row, build)


def test_workflow():
    text = Path(lab.WORKFLOW).read_text()
    doc = yaml.safe_load(text)
    assert doc["permissions"] == {"contents": "read", "actions": "read"}
    assert set(doc[True]) == {"workflow_dispatch"}
    assert set(doc[True]["workflow_dispatch"]["inputs"]) == {
        "reservation",
        "build_run",
        "scope",
    }
    assert not any(
        x in text
        for x in ("secrets.", "environment:", "continue-on-error", "--push", "write:")
    )
    job = doc["jobs"]["lab"]
    assert job["runs-on"] == "ubuntu-24.04"
    assert tuple(s["name"] for s in job["steps"] if "name" in s) == lab.STEPS
    assert [s["name"] for s in job["steps"] if "GH_TOKEN" in str(s)] == [lab.STEPS[1]]
    worker = lab.ROOT / "worker.sh"
    subprocess.run(["bash", "-n", worker], check=True)
    script = worker.read_text()
    assert (
        script.index("worker none")
        < script.index("docker load")
        < script.index('wait "$watch"')
        < script.index("mkdir public")
    )
    assert "--network host" not in script and "/var/run/docker.sock:" not in script


@pytest.mark.parametrize("phase", lab.PHASES)
def test_render_all_drivers_with_patch(tmp_path, phase):
    build, config = candidate()
    lab.render(tmp_path, phase, build, config, lab.predecessors(source(), build))
    tools = tmp_path / "tools"
    for path in tools.iterdir():
        if path.suffix == ".py":
            ast.parse(path.read_bytes())
        if path.suffix == ".sh":
            subprocess.run(["bash", "-n", path], check=True)
    assert (
        build["facts"][lab.policy.CPU]["config"][7:] in (tools / "image.py").read_text()
    )
    if phase == "workload":
        assert 'const version = "894"' in (tools / "segment.js").read_text()
    if phase in ("models", "history"):
        assert (tools / "cache.sh").is_file() and (tools / "gem.json").is_file()
    assert lab.dm.selection(build) is None


@pytest.mark.parametrize(
    "fault", ["source", "config", "archive", "version", "attempt", "phase"]
)
def test_no_input_substitution(tmp_path, fault):
    build, config = candidate()
    if fault == "archive":
        lab.candidate(build)["size"] += 1
    elif fault == "config":
        config += b"x"
    elif fault == "attempt":
        build["identity"]["attempt"] = 2
    elif fault in ("version", "source"):
        build[fault] = "bad;touch marker"
    with pytest.raises(Hold):
        lab.render(
            tmp_path, "../common" if fault == "phase" else "workload", build, config
        )


@pytest.mark.parametrize(
    "fault", ["", "origin", "runner", "cleanup", "artifact", "branch"]
)
def test_exact_job_and_scope(fault):
    _, _, data = actions()
    run = data["runs/42"]
    run["path"] = lab.WORKFLOW
    wf = data.pop("workflows/qualified-build.yml")
    wf["path"] = lab.WORKFLOW
    data["workflows/dind-qualification.yml"] = wf
    jobs = data["runs/42/attempts/1/jobs?per_page=100"]
    job = jobs["jobs"][0]
    jobs.update(total_count=1, jobs=[job])
    job.update(
        name="matrix",
        labels=["ubuntu-24.04"],
        steps=[
            {"status": "completed", "conclusion": "success", "name": name}
            for name in lab.STEPS
        ],
    )
    arts = data["runs/42/artifacts?per_page=100"]
    art = arts["artifacts"][0]
    arts.update(total_count=1, artifacts=[art])
    art["name"] = "dind-42-1-matrix"
    if fault == "origin":
        run["triggering_actor"]["id"] += 1
    if fault == "runner":
        job["runner_group_name"] = "self-hosted"
    if fault == "cleanup":
        job["steps"][3]["conclusion"] = "failure"
    if fault == "artifact":
        art["expired"] = True
    if fault == "branch":
        run["head_branch"] = "test/main"
    if fault:
        with pytest.raises(Hold):
            lab.observe(42, SHA, ("matrix",), data.__getitem__)
    else:
        assert lab.observe(42, SHA, ("matrix",), data.__getitem__)["jobs"] == {
            "matrix": job["id"]
        }


@pytest.mark.parametrize(
    "fault",
    [
        "",
        "gap",
        "recovery",
        "foreign",
        "tamper",
        "loss",
        "unknown",
        "stale",
        "continuity",
        "wrong floor",
    ],
)
def test_recheck_archive(tmp_path, fault):
    build, config = candidate()
    phase = "workload" if fault == "loss" else "history"
    if fault in ("continuity", "wrong floor"):
        phase = "continuity"
    ident = lab.identity(
        tmp_path, phase, 1000, build, source(), "f" * 40, config, "kit"
    )
    result = {
        "observations": {"history": "a" * 64},
        "recovered": 6 if fault == "recovery" else 7,
        "retrieved": 28,
        "snapshots": 9,
        "transfers": [2, 1],
    }
    if fault == "loss":
        result = {
            "observations": dict.fromkeys(
                ["workload", "verify", "segment", "backupcheck", "consent"], "a" * 64
            ),
            "metrics": {
                "requests": 180,
                "concurrency": 3,
                "records": 180,
                "errors": 0,
                "triple_overlap": 10,
                "peak_bytes": 123,
                "growth_bytes": 123,
                "final_records": 179,
            },
        }
    if phase == "continuity":
        result = {
            "observations": {"continuity": "a" * 64},
            "verified": lab.predecessors(source(), build).splitlines()
            if fault == "continuity"
            else [],
        }
    if fault == "unknown":
        result["extra"] = "private"
    start = 1798761600
    path = tmp_path / "archive.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(
            "identity.json",
            lab._canonical({**ident, "run": 1001} if fault == "foreign" else ident),
        )
        z.writestr("outcome.json", lab._canonical(result))
        z.writestr(
            "telemetry",
            "".join(
                f"{start + i} 3000000 2000000 30\n"
                for i in range(20)
                if fault != "gap" or i < 3 or i > 10
            ),
        )
    pin = {"digest": lab.digest(path.read_bytes()), "size": path.stat().st_size}
    if fault == "tamper":
        pin["digest"] = lab.digest(b"wrong")
    before = datetime.fromtimestamp(start - 30, UTC)
    after = datetime.fromtimestamp(start + (300000 if fault == "stale" else 30), UTC)
    job = {"started_at": before.isoformat(), "completed_at": after.isoformat()}
    if fault and fault != "continuity":
        with pytest.raises((Hold, subprocess.CalledProcessError)):
            lab.verify_archive(path, pin, tmp_path, ident, job, before, after)
    else:
        assert (
            lab.verify_archive(path, pin, tmp_path, ident, job, before, after)[
                "monitor"
            ]["samples"]
            == 20
        )


def test_credentialed_step_hands_off_only_verified_inputs(tmp_path):
    from io import BytesIO
    from tempfile import TemporaryDirectory

    build, config = candidate()
    inputs = source()
    head = "b" * 40
    with TemporaryDirectory(dir=tmp_path) as tmp:
        store = lab.EvidenceStore(Path(tmp) / "store")
        for raw in (b"original", config):
            store.ingest(BytesIO(raw), lab.digest(raw), len(raw))
        lab.stage_inputs(tmp_path, store, build, inputs, head)
    assert lab.staged_inputs(tmp_path) == (build, inputs, head)
    assert (tmp_path / "config").read_bytes() == config
    assert (tmp_path / "candidate.zip").read_bytes() == b"original"
    assert {p.name for p in tmp_path.iterdir()} == {"config", "input", "candidate.zip"}
    (tmp_path / "input").write_bytes(b"[]")
    with pytest.raises(Hold):
        lab.staged_inputs(tmp_path)


def test_model_jobs_enforce_cpu_only_before_starting_the_provider():
    for phase in ("history", "models"):
        script = (lab.ROOT / phase / "trial.sh").read_text()
        startup = script.split("start_ai(){", 1)[1].split("\n}", 1)[0]
        for device in ("dri", "kfd", "nvidiactl", "nvidia0"):
            assert startup.index("test ! -e /dev/" + device) < startup.index(
                "ollama serve"
            )
        for flag in (
            "CUDA_VISIBLE_DEVICES=-1",
            "ROCR_VISIBLE_DEVICES=-1",
            "OLLAMA_VULKAN=false",
            "OLLAMA_NO_CLOUD=1",
        ):
            assert "-e " + flag in startup
    assert 'ps[0]["size_vram"] == 0' in (lab.ROOT / "weights/live.py").read_text()


def test_reserved_worker_refuses_rehearsals_and_token_leaks(monkeypatch, tmp_path):
    env = dict(
        RUNNER_TEMP=str(tmp_path),
        RUNNER_ENVIRONMENT="github-hosted",
        PHASE="matrix",
        GITHUB_SHA=SHA,
        GITHUB_RUN_ID="1000",
        BUILD_RUN="941",
        GITHUB_EVENT_NAME="workflow_dispatch",
        GITHUB_ACTOR="wgross19",
        GITHUB_TRIGGERING_ACTOR="wgross19",
        GITHUB_ACTOR_ID=str(lab.hosted.OWNER),
        GITHUB_REPOSITORY=lab.REPOSITORY,
        GITHUB_REPOSITORY_ID=str(lab.hosted.FLEET_ID),
        GITHUB_REF_PROTECTED="true",
        GITHUB_RUN_ATTEMPT="1",
        GITHUB_REF="refs/heads/main",
        GITHUB_WORKFLOW_REF=f"{lab.REPOSITORY}/{lab.WORKFLOW}@refs/heads/main",
    )
    calls = []
    monkeypatch.setattr(lab.release_gate, "check_root", lambda: calls.append("checkout"))
    for key, value in {
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_REF": "refs/heads/rehearsal",
        "GITHUB_REF_PROTECTED": "false",
        "GITHUB_WORKFLOW_REF": "other",
        "GITHUB_TRIGGERING_ACTOR": "other",
        "GITHUB_RUN_ATTEMPT": "2",
        "RUNNER_ENVIRONMENT": "self-hosted",
    }.items():
        with pytest.raises(Hold, match="worker"):
            lab.worker("read", {**env, key: value})
    assert not calls and not (tmp_path / "lab").exists()
    for token in ("GH_TOKEN", "GITHUB_TOKEN"):
        with pytest.raises(Hold, match="offline credentials"):
            lab.worker("prepare", {**env, token: "unexpected"})
    assert calls == ["checkout", "checkout"]
