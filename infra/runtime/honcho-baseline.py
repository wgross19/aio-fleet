"""Compare previous public Honcho startup under controlled network conditions."""

import json
import platform
import re
import secrets
import time
from contextlib import ExitStack

from aio_fleet.baselines import URLS, docker, flags

IMAGES = {
    (
        "amd64",
        "v3.3.0-aio.2",
    ): "sha256:2f17f85fdca917621f184232e3574985254ac40eb738acb9ded7a9c8483fb199",
    (
        "amd64",
        "v3.3.0-aio.1",
    ): "sha256:7674c4fe8b7802a41c89123ceb2873b9634b8cea411f66b37d5a49be9f06c844",
    (
        "arm64",
        "v3.3.0-aio.2",
    ): "sha256:615af2b7aa219ae8128eb6996626f9b626af478fa3679b1b878757b980b8fa53",
    (
        "arm64",
        "v3.3.0-aio.1",
    ): "sha256:83c3e43cc79ef5f61e31260af4741255d9d884fcde7b5bb589f5de780a19c997",
}
APP = "honcho-aio"


def trial(ref, args, network, name):
    ready = False
    with ExitStack() as resources:
        docker(
            "run",
            "-d",
            "--name",
            name,
            "--network",
            network,
            "--cpus",
            "2",
            "--memory",
            "3072m",
            "--memory-swap",
            "3072m",
            *args,
            ref,
        )
        resources.callback(docker, "rm", "-fv", name)
        start = time.monotonic()
        while time.monotonic() - start < 120:
            if docker("inspect", "-f", "{{.State.Running}}", name) != "true":
                break
            try:
                r = docker("exec", name, "curl", "-fsS", "--max-time", "4", URLS[APP])
                if json.loads(r).get("status") == "ok":
                    ready = True
                    break
            except (RuntimeError, ValueError):
                pass
            time.sleep(4)
        logs = docker("logs", "--tail", "500", name).lower()
        # Return categorical diagnostics only, never raw logs or fixture settings.
        categories = {
            "binary": r"exec format error",
            "dns": r"name resolution|getaddrinfo|could not resolve|name or service not known",
            "network": r"network is unreachable|connecterror|connectionerror|unable to connect|failed to establish",
            "download": r"tiktoken|huggingface|download",
            "out_of_memory": r"out of memory|cannot allocate",
            "storage": r"permission denied|no space left",
            "migration": r"alembic|migration",
            "identity": r"authentication failed",
            "traceback": r"traceback",
        }
        return {
            "ready": ready,
            "elapsed": round(time.monotonic() - start, 2),
            "signals": [
                k for k, pattern in categories.items() if re.search(pattern, logs)
            ],
        }


def main():
    arch = {"x86_64": "amd64", "aarch64": "arm64"}[platform.machine()]
    for (cpu, version), digest in IMAGES.items():
        if cpu != arch:
            continue
        ref = "dub19/honcho-aio@" + digest
        docker("pull", ref, timeout=600)
        name = "network-trial-" + secrets.token_hex(6)
        args = flags(APP)
        with ExitStack() as stack:
            for kind in ("bridge", "isolated", "none"):
                network = "none"
                if kind != "none":
                    network = name + "-" + kind
                    docker(
                        "network",
                        "create",
                        *(["--internal"] if kind == "isolated" else []),
                        network,
                    )
                    stack.callback(docker, "network", "rm", network)
                result = trial(ref, args, network, name)
                print(
                    json.dumps(
                        dict(
                            version=version,
                            digest=digest,
                            arch=arch,
                            network=kind,
                            **result,
                        )
                    ),
                    flush=True,
                )
                if "binary" in result["signals"] and not result["ready"]:
                    print(
                        "Image execution failed. Additional network settings cannot repair the binary."
                    )
                    break
                if not result["ready"]:
                    print(
                        "::warning::Previous image failed the startup observation. No release qualification is granted."
                    )


if __name__ == "__main__":
    main()
