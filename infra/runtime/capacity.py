"""Bounded, native fixture workloads on dedicated GitHub-hosted runners."""

import json
import os
import platform
import re
import secrets
import threading
import time
from contextlib import ExitStack, contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path

from migration_replay import image
from stateful import (
    GBRAIN,
    HONCHO,
    Brain,
    Memory,
    copy_restore,
    docker,
    mounts,
    require,
    seed_brain,
    stage_identity,
    volumes,
    wait_for_snapshot_source,
    wait_for_snapshot_storage,
    wait_ready,
)

from aio_fleet import fastcrw_probe as fast
from aio_fleet.baselines import PATHS, sample

# A constrained workload observation, never a global hardware recommendation.
MEMORY_MIB = {GBRAIN: 1536, HONCHO: 1280, fast.APP: 512}
REPEATS = 6


def limits(app):
    size = f"{MEMORY_MIB[app]}m"
    return ["--cpus", "1", "--memory", size, "--memory-swap", size]


def validate(app, cpu, mem, swap, events):
    quota, period = map(int, cpu.split())
    require(
        quota == period
        and quota > 0
        and int(mem) == MEMORY_MIB[app] * 1024**2
        and int(swap) == 0,
        "Requested resource limits not in effect",
    )
    counters = dict(line.split() for line in events.splitlines())
    require(
        all(counters.get(key) == "0" for key in ("oom", "oom_kill")),
        "Workload ran out of memory",
    )


def audit(name, app):
    def stat(key):
        return docker("exec", name, "cat", "/sys/fs/cgroup/" + key)

    validate(
        app,
        stat("cpu.max"),
        stat("memory.max"),
        stat("memory.swap.max"),
        stat("memory.events"),
    )


@contextmanager
def run(app, config, data, env, network, extra, phase, reports=None, git_identity=None):
    if reports is not None:
        env = {**env, "FLEET_REDACTION_CANARY": secrets.token_hex(24)}
    start = time.monotonic()
    cid = docker(
        "run",
        "-d",
        "--network",
        network,
        *limits(app),
        *mounts(data),
        *extra,
        *(arg for k, v in env.items() for arg in ("-e", k + "=" + v)),
        config,
    )
    require(re.fullmatch("[a-f0-9]{64}", cid), "Expected owned container")
    try:
        require(docker("inspect", "-f", "{{.Image}}", cid) == config, "Image mismatch")
        if app != fast.APP:
            wait_ready(cid, app)
        prior = []
        if app == GBRAIN and phase == "install":
            # Docker creates a new cgroup on restart after explicit consent.
            # Preserve the first phase's peak and reject OOM in either group.
            def capture():
                prior.append(sample(cid, app))
                audit(cid, app)

            wait_for_snapshot_source(cid, git_identity, capture)
        before = sample(cid, app)
        ready = time.monotonic() - start
        audit(cid, app)
        elapsed = []
        yield cid, elapsed
        after = sample(cid, app)
        audit(cid, app)
        require(len(elapsed) == REPEATS and min(elapsed) > 0, "Incomplete workload")
        report = {
            "app": app,
            "phase": phase,
            "image": config,
            "ram_mib": MEMORY_MIB[app],
            "cpus": 1,
            "ready_including_probes_ms": round(ready * 1000),
            "workload_ms": elapsed,
            "data_before": before["data_bytes"],
            "data_after": after["data_bytes"],
            "peak_bytes": after["peak_memory_bytes"],
            "cpu_usec": after["cpu_usec"],
            "image_bytes": int(docker("image", "inspect", "-f", "{{.Size}}", config)),
            "minimum_established": False,
        }
        if prior:
            (first,) = prior
            report["data_before"] = first["data_bytes"]
            report["peak_bytes"] = max(first["peak_memory_bytes"], report["peak_bytes"])
            report["cpu_usec"] += first["cpu_usec"]
        if reports is not None:
            from aio_fleet.release_build import diagnostics

            markers = [
                v
                for k, v in env.items()
                if k.endswith(("CANARY", "PASSWORD", "KEY", "TOKEN")) and v
            ]
            diagnostics(app, cid, markers)
            reports.append(report)
        docker("stop", "-t", "45", cid)
        print("Capacity", json.dumps(report, sort_keys=True), flush=True)
    finally:
        docker("rm", "-fv", cid)


def exercise(times, check):
    for _ in range(REPEATS):
        start = time.monotonic()
        check()
        times.append(round((time.monotonic() - start) * 1000, 2))


def crawler(config, stack, reports=None):
    network = "capacity-" + secrets.token_hex(12)
    docker("network", "create", "--internal", network)
    stack.callback(docker, "network", "rm", network)
    gateway = docker(
        "network", "inspect", "-f", "{{(index .IPAM.Config 0).Gateway}}", network
    )
    server = stack.enter_context(ThreadingHTTPServer((gateway, 0), fast.Fixture))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stack.callback(server.shutdown)
    url = f"http://{gateway}:{server.server_port}"
    env = {
        "CRW_SEARCH__SEARXNG_URL": url,
        "CRW_RENDERER__MODE": "lightpanda",
        "CRW_ALLOW_LOOPBACK_FOR_TESTS": "1",
    }
    data = volumes(stack, PATHS[fast.APP])
    for phase in ("install", "recreate"):
        with run(fast.APP, config, data, env, network, [], phase, reports) as (
            cid,
            times,
        ):
            if phase == "install":
                docker(
                    "exec",
                    cid,
                    "sh",
                    "-ec",
                    "echo test >/config/marker; echo test >/data/marker",
                )
            for path in PATHS[fast.APP]:
                require(
                    docker("exec", cid, "cat", path + "/marker") == "test",
                    "Lost volume marker",
                )
            exercise(times, lambda: fast.verify(cid, url))


def stateful(app, config, stack, reports=None):
    case = Brain() if app == GBRAIN else Memory(config, stack)
    env = {**case.env, "POSTGRES_PASSWORD": secrets.token_hex(24)}
    data = volumes(stack, PATHS[app])
    recovery = volumes(stack, PATHS[app])
    staging = volumes(stack, ("/backups", "/restore"))
    require(
        set(data.values()).isdisjoint(recovery.values()), "Overlapping recovery volumes"
    )
    identity = seed_brain(config, data) if app == GBRAIN else None

    def boot(phase, dirs):
        return run(
            app, config, dirs, env, case.network, case.extra, phase, reports, identity
        )

    with boot("install", {**data, **staging}) as (cid, times):
        case.seed(cid)
        exercise(times, lambda: case.check(cid))
        if app == GBRAIN:
            wait_for_snapshot_storage(cid)
        for attempt in range(3):
            try:
                point = docker("exec", cid, "aio", "backup", "create", timeout=600)
                break
            except RuntimeError as exc:
                if "files changed" not in str(exc) or attempt == 2:
                    raise
                time.sleep(10)
        require(re.fullmatch("[0-9]{8}T[0-9]{6}Z-manual", point), "Invalid point")
        for op in ("verify", "restore"):
            docker("exec", cid, "aio", "backup", op, point, timeout=600)
        if app == GBRAIN:
            stage_identity(cid, point)
        usage = docker("exec", cid, "du", "-sk", "/backups", "/restore")
        print(
            "Staging bytes",
            json.dumps(
                {
                    path: int(size) * 1024
                    for size, path in (line.split() for line in usage.splitlines())
                }
            ),
            flush=True,
        )
    copy_restore(config, app, point, staging["/restore"], recovery)
    with boot("restore", recovery) as (cid, times):
        case.check(cid)
        case.edit(cid)
        exercise(times, lambda: case.check(cid, True))
    with boot("recreate", recovery) as (cid, times):
        exercise(times, lambda: case.check(cid, True))


def main():
    require(
        os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
        and not os.getenv("DOCKER_HOST")
        and not os.getenv("DOCKER_CONTEXT"),
        "Disposable runner required",
    )
    arch = {"x86_64": "amd64", "aarch64": "arm64"}[platform.machine()]
    app = os.environ["APP"]
    require(
        app in MEMORY_MIB and (app != fast.APP or arch == "amd64"),
        "Unsupported fixture",
    )
    config = image("settings:local", arch)
    reports = [] if os.environ.get("FLEET_CAPACITY_RECEIPT") == "1" else None
    if reports is not None:
        require(
            config == json.loads(Path("candidate.json").read_bytes())["config"],
            "Capacity image differs",
        )
    with ExitStack() as stack:
        if app == fast.APP:
            crawler(config, stack, reports)
        else:
            stateful(app, config, stack, reports)
    if reports is not None:
        from aio_fleet.release_build import record

        record(reports)
    print("Completed constrained trial", app, arch, flush=True)


if __name__ == "__main__":
    main()
