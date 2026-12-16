"""Exercise the pinned FastCRW wrapper without any host mounts, keys or published ports."""

import json
import os
import platform
import secrets
import threading
import time
from contextlib import ExitStack
from http.server import ThreadingHTTPServer

from migration_replay import image
from settings_replay import (
    ENGINE_DEFAULTS,
    FAST,
    PORT,
    Fixture,
    boot,
    engine_refused,
    messages,
    verify_history,
)
from stateful import docker, request, require, volumes

CASES = {
    "defaults": {**ENGINE_DEFAULTS, PORT: "3000"},
    "custom-port": {**ENGINE_DEFAULTS, PORT: "3311"},
    "blank": dict.fromkeys((*ENGINE_DEFAULTS, PORT), ""),
    "current": {},
}
HEALTH = [
    "--health-interval",
    "2s",
    "--health-start-period",
    "2s",
    "--health-retries",
    "20",
]


def healthy(cid, config, port, keys):
    require(docker("inspect", "-f", "{{.Image}}", cid) == config, "Unexpected image")
    for _ in range(55):
        status = docker("inspect", "-f", "{{.State.Health.Status}}", cid)
        if status == "healthy":
            break
        require(
            docker("inspect", "-f", "{{.State.Running}}", cid) == "true",
            "Service exited",
        )
        time.sleep(1)
    else:
        try:
            live = request(cid, f"http://127.0.0.1:{port}/health")[0] == 200
        except RuntimeError:
            live = False
        if live:
            raise RuntimeError("Docker health check failed with a working API")
        if engine_refused(messages(cid)):
            raise RuntimeError(
                "Listener failed because the engine settings reached the parser"
            )
        raise RuntimeError("Both Docker health and listener check failed")
    url = f"http://127.0.0.1:{port}"
    require(request(cid, url + "/health")[0] == 200, "Listener failed")
    if port != "3000":
        docker(
            "exec",
            cid,
            "sh",
            "-ec",
            "! curl -sS --max-time 3 http://127.0.0.1:3000/health",
        )
    for key in (None, "invalid-fixture", *keys):
        code, body = request(
            cid, url + "/v1/search", {"query": "orbital", "limit": 1}, token=key
        )
        if key in keys:
            require(
                code == 200
                and "OrbitalFixture572" in json.dumps(json.loads(body)["data"]),
                "Keyed search failed",
            )
        else:
            require(code == 401, "Unprotected search")


def trial(config, stack):
    network = "legacy-" + secrets.token_hex(12)
    docker("network", "create", "--internal", network)
    stack.callback(docker, "network", "rm", network)
    gateway = docker(
        "network", "inspect", "-f", "{{(index .IPAM.Config 0).Gateway}}", network
    )
    server = stack.enter_context(ThreadingHTTPServer((gateway, 0), Fixture))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stack.callback(server.shutdown)
    keys = [secrets.token_hex(24) for _ in range(2)]
    saved = {
        "CRW_SEARCH__SEARXNG_URL": f"http://{gateway}:{server.server_port}",
        "CRW_RENDERER__MODE": "lightpanda",
        "CRW_AUTH__API_KEYS": ",".join(keys),
        "CRW_MEM_LIMIT": "2g",
    }
    verify_history(FAST, saved)
    saved["CRW_ALLOW_LOOPBACK_FOR_TESTS"] = "1"
    data = volumes(stack, ("/config", "/data"))
    for label, changes in CASES.items():
        port = changes.get(PORT) or "3000"
        with boot(config, network, data, {**saved, **changes}, HEALTH) as cid:
            healthy(cid, config, port, keys)
            checks = json.loads(docker("exec", cid, "aio", "doctor", "--json"))[
                "checks"
            ]
            require(
                {c["name"] for c in checks if c["status"] == "pass"}
                >= {"api", "api-port", "renderer", "storage"},
                "Incorrect port or missing listener in doctor",
            )
            if label == "defaults":
                docker(
                    "exec",
                    cid,
                    "sh",
                    "-ec",
                    "echo original >/config/marker; echo payload >/data/marker",
                )
            for path, value in (("/config", "original"), ("/data", "payload")):
                require(
                    docker("exec", cid, "cat", path + "/marker") == value,
                    "Missing retained marker",
                )
            print(
                "Verified Docker health, doctor, protected search and storage",
                label,
                port,
                flush=True,
            )
    for key in ENGINE_DEFAULTS:
        sentinel = secrets.token_hex(20)
        with boot(
            config, network, data, {**saved, **ENGINE_DEFAULTS, key: sentinel}
        ) as cid:
            code = docker("wait", cid, timeout=60)
            log = messages(cid)
            require(
                code not in ("0", "137")
                and "Unsupported saved search engine setting" in log
                and all(value not in log for value in (sentinel, *keys)),
                "Expected redacted refusal",
            )
            print("Verified custom engine refusal", key, flush=True)
    with boot(config, network, data, {**saved, **CASES["defaults"]}, HEALTH) as cid:
        healthy(cid, config, "3000", keys)
        require(
            docker("exec", cid, "cat", "/config/marker", "/data/marker")
            == "original\npayload",
            "Refused start changed storage",
        )
        print("Verified recovery with the original saved defaults", flush=True)


def main():
    require(
        os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
        and not os.getenv("DOCKER_HOST")
        and not os.getenv("DOCKER_CONTEXT")
        and platform.machine() == "x86_64",
        "Disposable AMD64 runner required",
    )
    with ExitStack() as stack:
        trial(image("compat:local", "amd64"), stack)


if __name__ == "__main__":
    main()
