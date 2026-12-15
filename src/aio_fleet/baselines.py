"""Measure disposable public images. Results characterize one workload, never a release pass."""

import argparse
import json
import os
import platform
import secrets
import subprocess
import time
from pathlib import Path

from aio_fleet.manifest import load_manifest
from aio_fleet.nightly import prior_releases
from aio_fleet.public_release import DIGEST

URLS = {
    "gbrain-aio": "https://127.0.0.1:3132/health",
    "fastcrw-aio": "http://127.0.0.1:3000/health",
    "honcho-aio": "http://127.0.0.1:8000/health",
}
PATHS = {
    "fastcrw-aio": ["/config", "/data"],
    "honcho-aio": ["/data/postgres", "/data/redis", "/var/lib/honcho"],
    "gbrain-aio": ["/data/aio", "/source/brain"],
}


def docker(*args, timeout=180):
    result = subprocess.run(
        ["docker", *args],
        timeout=timeout,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    if result.returncode:
        raise RuntimeError("Docker " + args[0] + " failed")
    if args[0] == "logs":
        return result.stdout + result.stderr
    return result.stdout.strip()


def resolve(image, version, arch):
    ref = f"{image}:{version}"
    index = json.loads(docker("buildx", "imagetools", "inspect", "--raw", ref))
    manifests = index.get("manifests")
    if manifests is None:
        digest = docker(
            "buildx", "imagetools", "inspect", "--format", "{{.Manifest.Digest}}", ref
        )
    else:
        matches = [
            item["digest"]
            for item in manifests
            if item.get("platform", {}).get("os") == "linux"
            and item["platform"].get("architecture") == arch
        ]
        if len(matches) != 1:
            raise ValueError("Expected exactly one native image")
        digest = matches[0]
    if not DIGEST.fullmatch(digest):
        raise ValueError("Invalid manifest digest")
    return digest


def flags(app):
    env = {}
    if app != "fastcrw-aio":
        env["POSTGRES_PASSWORD"] = secrets.token_hex(24)
    if app == "gbrain-aio":
        env.update(
            AIO_APPDATA="/data/aio",
            GBRAIN_ADMIN_BOOTSTRAP_TOKEN=secrets.token_hex(24),
            GBRAIN_LAN_BIND="127.0.0.1",
            GBRAIN_PUBLIC_URL="https://127.0.0.1:3132",
        )
    if app == "honcho-aio":
        env.update(
            CHAT_MODEL="local/dummy-chat",
            EMBEDDING_MODEL="local/dummy-embedding",
            LOCAL_BASE_URL="http://127.0.0.1:9",
            EMBEDDING_VECTOR_DIMENSIONS="768",
        )
    options = []
    for k, v in env.items():
        options.extend(["-e", f"{k}={v}"])
    for path in PATHS[app]:
        options.extend(["-v", path])
    return options


def sample(name, app):
    started = time.monotonic()
    while time.monotonic() - started < (420 if app == "honcho-aio" else 240):
        if docker("inspect", "-f", "{{.State.Running}}", name) != "true":
            raise RuntimeError("early exit")
        try:
            docker(
                "exec", name, "curl", "--max-time", "4", "-kfsS", URLS[app], timeout=10
            )
            break
        except RuntimeError:
            time.sleep(3)
    else:
        raise RuntimeError("health check timed out")
    elapsed = round(time.monotonic() - started, 2)
    for _ in range(10):
        docker("exec", name, "curl", "--max-time", "5", "-kfsS", URLS[app])
    peak = int(docker("exec", name, "cat", "/sys/fs/cgroup/memory.peak"))
    cpu = int(
        dict(
            line.split()
            for line in docker(
                "exec", name, "cat", "/sys/fs/cgroup/cpu.stat"
            ).splitlines()
        )["usage_usec"]
    )
    size = (
        sum(
            int(line.split()[0])
            for line in docker("exec", name, "du", "-sk", *PATHS[app]).splitlines()
        )
        * 1024
    )
    return dict(
        ready_seconds=elapsed, peak_memory_bytes=peak, cpu_usec=cpu, data_bytes=size
    )


def measure(repo, version, arch):
    app = repo.name
    record = dict(
        app=app,
        version=version,
        arch=arch,
        workload="fresh + 10 health requests, restart + 10 health requests",
        dataset="empty",
        memory_limit_mib=3072,
        cpu_limit=2,
        minimum_established=False,
    )
    error_types = (
        RuntimeError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.TimeoutExpired,
    )
    for registry, image in [
        ("dockerhub", repo.image_name),
        ("ghcr", "ghcr.io/" + repo.github_repo),
    ]:
        try:
            record[registry] = resolve(image, version, arch)
        except error_types:
            record[registry] = None
    record["matched"] = bool(
        record["dockerhub"] and record["dockerhub"] == record["ghcr"]
    )
    digest = record["dockerhub"]
    if not digest:
        return {**record, "issue": "Docker Hub version or architecture unavailable"}
    ref = f"{repo.image_name}@{digest}"
    name = "factory-baseline-" + secrets.token_hex(8)
    stage = "pull"
    try:
        docker("pull", ref, timeout=600)
        if docker("image", "inspect", "-f", "{{.Architecture}}", ref) != arch:
            raise RuntimeError("wrong platform")
        record["image_bytes"] = int(docker("image", "inspect", "-f", "{{.Size}}", ref))
        stage = "first boot"
        docker(
            "run",
            "-d",
            "--name",
            name,
            "--network",
            "none",
            "--memory",
            "3072m",
            "--memory-swap",
            "3072m",
            "--cpus",
            "2",
            *flags(app),
            ref,
        )
        record["install"] = sample(name, app)
        stage = "restart"
        docker("restart", name)
        record["restart"] = sample(name, app)
    except error_types as exc:
        if stage != "pull":
            try:
                logs = docker("logs", "--tail", "250", name, timeout=15).lower()
                record["signals"] = [
                    label
                    for label in (
                        "exec format error",
                        "permission denied",
                        "out of memory",
                        "connection refused",
                        "database system is ready",
                        "requires",
                        "missing",
                        "authentication failed",
                        "traceback",
                        "invalid",
                        "failed",
                        "caddy",
                        "embed",
                        "postgres",
                        "redis",
                        "migration",
                    )
                    if label in logs
                ]
                record["oom"] = (
                    docker("inspect", "-f", "{{.State.OOMKilled}}", name) == "true"
                )
            except (RuntimeError, subprocess.TimeoutExpired):
                record["signals"] = ["unavailable"]
        record["issue"] = (
            stage
            + " / "
            + (str(exc) if type(exc) is RuntimeError else type(exc).__name__)
        )
    finally:
        if stage != "pull":
            try:
                docker("rm", "-fv", name)
            except RuntimeError:
                record["issue"] = "container launch or cleanup failed"
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", choices=URLS)
    args = parser.parse_args()
    if os.getenv("RUNNER_ENVIRONMENT") != "github-hosted" or os.getenv("DOCKER_HOST"):
        raise SystemExit("Use a disposable hosted runner")
    arch = {"aarch64": "arm64", "x86_64": "amd64"}[platform.machine()]
    repo = load_manifest(Path("fleet.yml")).repo(args.app)
    if "linux/" + arch not in repo.get("publish_platforms").split(","):
        raise SystemExit("Unsupported platform")
    versions = prior_releases(repo)
    os.environ.pop("GITHUB_TOKEN", None)
    if len(versions) != 2:
        raise SystemExit("Two published releases are required")
    records = []
    for version in versions:
        record = measure(repo, version, arch)
        print(json.dumps(record), flush=True)
        records.append(record)
        Path("observations.json").write_text(json.dumps(records, indent=2) + "\n")
    if any("issue" in row or not row["matched"] for row in records):
        print(
            "::warning::Historical baseline incomplete. This does not qualify an upgrade."
        )


if __name__ == "__main__":
    main()
