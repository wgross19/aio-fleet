"""Isolated historical API continuity. Never qualifies a release by itself."""

import json
import os
import platform
import secrets
import subprocess
import time
from contextlib import ExitStack
from functools import cache
from urllib.parse import quote

IMAGES = {
    "amd64": {
        "v3.3.0-aio.2": "2f17f85fdca917621f184232e3574985254ac40eb738acb9ded7a9c8483fb199",
        "v3.3.0-aio.1": "7674c4fe8b7802a41c89123ceb2873b9634b8cea411f66b37d5a49be9f06c844",
        "v3.1.0-aio.1": "d8dfb758c491691af82f2fee2e125555ba7473c10209a4b72d05e804ad7de284",
    },
    "arm64": {
        "v3.3.0-aio.2": "615af2b7aa219ae8128eb6996626f9b626af478fa3679b1b878757b980b8fa53",
        "v3.3.0-aio.1": "83c3e43cc79ef5f61e31260af4741255d9d884fcde7b5bb589f5de780a19c997",
        "v3.1.0-aio.1": "d57a90ffb31691e22063fd022a5a6ec58d0470505da6ac8b2d7a6e90fc87dede",
    },
}
# Both releases packaged the x86_64 s6 overlay in their ARM64 image.
# Never infer this failure for an unknown release or a generic boot timeout.
RECOVERY_SEEDS = {
    ("arm64", "v3.3.0-aio.1"): "v3.3.0-aio.2",
    ("arm64", "v3.1.0-aio.1"): "v3.3.0-aio.2",
}


class PullFailure(RuntimeError):
    """A failed transport operation. Never include raw registry output."""


def pull_error(stderr):
    message = stderr.lower()
    for category, markers in (
        (
            "integrity",
            (
                "digest mismatch",
                "checksum",
                "failed verification",
                "invalid digest",
                "does not match",
                "unexpected digest",
            ),
        ),
        ("local storage", ("no space left", "disk quota", "read-only file system")),
        ("rate limit", ("too many requests", "ratelimit", "toomanyrequests", "429")),
        ("timeout", ("timed out", "timeout", "deadline exceeded")),
        (
            "availability",
            ("manifest unknown", "not found", "unavailable", "connection", "eof"),
        ),
    ):
        if any(key in message for key in markers):
            if category in {"integrity", "local storage"}:
                return RuntimeError("Historical pull failed: " + category)
            return PullFailure(category)
    return PullFailure("registry or network")


def docker(*args, timeout=120):
    result = subprocess.run(
        ["docker", *args],
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
    )
    if result.returncode:
        if args[0] == "pull":
            raise pull_error(result.stderr)
        raise RuntimeError("Docker operation failed: " + args[0])
    return result.stdout.strip()


@cache
def historical_image(arch, tag):
    """Resolve a native digest once per runner, including repeated recovery seeds."""
    if tag not in IMAGES.get(arch, {}):
        raise ValueError("Unknown historical platform or version")
    pin = "@sha256:" + IMAGES[arch][tag]
    for source in ("dub19/honcho-aio", "ghcr.io/wgross19/honcho-aio"):
        ref = source + pin
        try:
            docker("pull", "-q", ref, timeout=300)
        except (PullFailure, subprocess.TimeoutExpired) as exc:
            reason = str(exc) if isinstance(exc, PullFailure) else "timeout"
            print(f"::warning::Historical pull failed for {ref} ({reason})", flush=True)
            continue
        native, _, raw = docker(
            "image",
            "inspect",
            "-f",
            "{{.Os}}/{{.Architecture}} {{json .RepoDigests}}",
            ref,
        ).partition(" ")
        refs = json.loads(raw)
        if (
            native != "linux/" + arch
            or not isinstance(refs, list)
            or not any(
                value == ref
                or (source.startswith("dub19/") and value == "docker.io/" + ref)
                for value in refs
            )
        ):
            raise RuntimeError("Unexpected historical platform or digest")
        print("Verified historical pull", arch, ref, flush=True)
        return ref
    raise RuntimeError("Neither registry supplied the pinned historical image")


def exercise(arch, version, candidate):
    if version not in IMAGES.get(arch, {}):
        raise ValueError("Unknown historical platform or version")
    seed_version = RECOVERY_SEEDS.get((arch, version), version)
    name = "history-" + secrets.token_hex(8)

    def api(path, body=None):
        args = (
            []
            if body is None
            else ["-H", "Content-Type: application/json", "-d", json.dumps(body)]
        )
        return json.loads(
            docker(
                "exec",
                name,
                "curl",
                "-fsS",
                "--max-time",
                "10",
                *args,
                "http://127.0.0.1:8000" + path,
            )
        )

    ws = "/v3/workspaces/replay"
    url = ws + "/sessions/history/messages"

    def post(text):
        response = api(url, {"messages": [{"peer_id": "user", "content": text}]})
        rows = response if isinstance(response, list) else response["messages"]
        if len(rows) != 1 or not rows[0]["id"]:
            raise RuntimeError("Expected one stored message")
        return rows[0]["id"]

    def verify(key, text):
        row = api(url + "/" + quote(key, safe=""))
        if row["id"] != key or row["content"] != text:
            raise RuntimeError("Incorrect persisted message")

    with ExitStack() as resources:
        docker("network", "create", name)
        resources.callback(docker, "network", "rm", name)
        flags = [
            "--pull=never",
            "--network",
            name,
            "--name",
            name,
            "--cpus",
            "2",
            "--memory",
            "3g",
            "--memory-swap",
            "3g",
            "-e",
            "POSTGRES_PASSWORD=" + secrets.token_hex(24),
            "-e",
            "CHAT_MODEL=local/dummy-chat",
            "-e",
            "EMBEDDING_MODEL=local/dummy-embedding",
            "-e",
            "LOCAL_BASE_URL=http://127.0.0.1:9",
            "-e",
            "EMBEDDING_VECTOR_DIMENSIONS=768",
        ]
        for path in ("/data/postgres", "/data/redis", "/var/lib/honcho"):
            volume = docker("volume", "create")
            resources.callback(docker, "volume", "rm", volume)
            flags.extend(["-v", volume + ":" + path])

        def boot(ref, stack):
            docker("run", "-d", *flags, ref)
            stack.callback(docker, "rm", "-fv", name)
            for _ in range(90):
                if docker("inspect", "-f", "{{.State.Running}}", name) != "true":
                    raise RuntimeError("Early exit")
                try:
                    if api("/health").get("status") == "ok":
                        return
                except (ValueError, RuntimeError):
                    pass
                time.sleep(2)
            raise RuntimeError("Health timeout")

        # A previously non-booting image cannot seed an installation. Prove
        # recovery after the failed start using a working sibling as the seed.
        with ExitStack() as seed:
            boot(historical_image(arch, seed_version), seed)
            for path, value in (
                ("/v3/workspaces", "replay"),
                (ws + "/peers", "user"),
                (ws + "/sessions", "history"),
            ):
                api(path, {"id": value})
            old = post("before upgrade")
            verify(old, "before upgrade")
            docker("stop", name)
        if seed_version != version:
            with ExitStack() as failure:
                docker("run", "-d", *flags, historical_image(arch, version))
                failure.callback(docker, "rm", "-fv", name)
                status = docker("wait", name, timeout=40)
                logs = subprocess.run(
                    ["docker", "logs", name],
                    check=False,
                    capture_output=True,
                    timeout=15,
                )
                if (
                    not status.isdecimal()
                    or int(status) == 0
                    or logs.returncode != 0
                    or b"exec format error" not in (logs.stdout + logs.stderr).lower()
                ):
                    raise RuntimeError("Expected historical binary failure")
                print(
                    f"::warning::{version} {arch} failed as expected. "
                    f"Testing recovery from the {seed_version} seed only."
                )
        with ExitStack() as upgraded:
            boot(candidate, upgraded)
            verify(old, "before upgrade")
            fresh = post("after upgrade")
            verify(fresh, "after upgrade")
            docker("stop", name)
        with ExitStack() as recreated:
            boot(candidate, recreated)
            verify(old, "before upgrade")
            verify(fresh, "after upgrade")
            print(
                "Verified",
                arch,
                version,
                "recovery" if seed_version != version else "upgrade",
                "seed",
                seed_version,
                "peak bytes",
                docker("exec", name, "cat", "/sys/fs/cgroup/memory.peak"),
                flush=True,
            )


if __name__ == "__main__":
    if os.getenv("RUNNER_ENVIRONMENT") != "github-hosted" or os.getenv("DOCKER_HOST"):
        raise SystemExit("Hosted runner required")
    cpu = {"x86_64": "amd64", "aarch64": "arm64"}[platform.machine()]
    local = docker("image", "inspect", "-f", "{{.Id}}", "honcho-replay:local")
    if docker("image", "inspect", "-f", "{{.Architecture}}", local) != cpu:
        raise SystemExit("Wrong native image")
    print("Candidate", cpu, local, flush=True)
    for previous, digest in IMAGES[cpu].items():
        print("Testing", previous, cpu, "sha256:" + digest, flush=True)
        exercise(cpu, previous, local)
