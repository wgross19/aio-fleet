"""Replay saved catalog fields on disposable native images, without host ports."""

import json
import os
import platform
import re
import secrets
import subprocess
import threading
import time
from contextlib import ExitStack, contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path

import yaml
from stateful import (
    HONCHO,
    MOUNTS,
    Memory,
    docker,
    mounts,
    request,
    require,
    volumes,
    wait_ready,
)

from aio_fleet.fastcrw_probe import APP as FAST
from aio_fleet.fastcrw_probe import Fixture

ENGINE_DEFAULTS = {
    "CRW_SEARCH__GITHUB_ENGINES": "github",
    "CRW_SEARCH__RESEARCH_ENGINES": "arxiv,crossref,google scholar,semantic scholar",
}
PORT = "CRW_SERVER__PORT"


def verify_history(app, saved):
    record = yaml.safe_load(Path("tests/fixtures/catalog-history.yml").read_text())[app]
    reference = record["reference"]
    require(set(saved) <= set(reference["variables"]), "Unrecognized saved field")
    require(
        reference["ports"] == (["3000:tcp"] if app == FAST else ["8000:tcp"]),
        "Port changed",
    )
    paths = [] if app == FAST else [p + ":rw" for p in MOUNTS[app]]
    require(reference["paths"] == paths, "Unexpected catalog storage")
    expected = [{PORT, *ENGINE_DEFAULTS}, set()] if app == FAST else [set()]
    for group, fields in zip(record["history"], expected, strict=True):
        delta = group["delta"]
        require(
            not delta["absent"] and set(delta["legacy"].get("variables", [])) == fields,
            "Update saved-settings cases for new historical layout",
        )
        print(
            "Saved layout",
            app,
            len(group["revisions"]),
            "revisions",
            sorted(fields),
            flush=True,
        )


@contextmanager
def boot(image, network, paths, env, extra=()):
    flags = [v for k, value in env.items() for v in ("-e", k + "=" + value)]
    cid = docker(
        "run",
        "-d",
        "--network",
        network,
        "--memory",
        "3g",
        "--memory-swap",
        "3g",
        "--cpus",
        "2",
        *flags,
        *mounts(paths),
        *extra,
        image,
    )
    require(re.fullmatch("[a-f0-9]{64}", cid), "Expected disposable container")
    try:
        yield cid
        docker("stop", "-t", "40", cid)
    finally:
        docker("rm", "-fv", cid)


def messages(cid):
    # Do not forward either stream, which may contain saved settings.
    result = subprocess.run(
        ["docker", "logs", "--tail", "120", cid],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    require(result.returncode == 0, "Unable to verify refusal")
    return result.stdout + result.stderr


def engine_refused(log):
    return bool(
        re.search(r"(github|research)_engines", log, re.IGNORECASE)
        and re.search(
            r"expected (?:a |an )?(?:sequence|array|list)", log, re.IGNORECASE
        )
    )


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


def fast(config, stack):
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


def honcho(image, stack):
    case = Memory(image, stack)
    paths = volumes(stack, MOUNTS[HONCHO])
    secret = secrets.token_hex(32)
    saved = {
        "POSTGRES_PASSWORD": secrets.token_hex(24),
        "POSTGRES_USER": "postgres",
        "POSTGRES_DB": "honcho",
        "AUTH_JWT_SECRET": secret,
        "SENTRY_ENABLED": "false",
        "TELEMETRY_ENABLED": "false",
        "METRICS_ENABLED": "false",
        "DERIVER_WORKERS": "2",
        **{
            k: v
            for k, v in case.env.items()
            if not k.startswith(("TIKTOKEN_", "DERIVER_"))
        },
    }
    verify_history(HONCHO, saved)

    def recreate(jwt):
        return boot(
            image,
            case.network,
            paths,
            {**case.env, **saved, "AUTH_JWT_SECRET": jwt},
            case.extra,
        )

    with recreate(secret) as cid:
        wait_ready(cid, HONCHO)
        case.seed(cid)
    with recreate("") as cid:
        wait_ready(cid, HONCHO)
        require(
            docker("exec", cid, "cat", "/var/lib/honcho/.aio-jwt") == secret,
            "Saved signing key changed",
        )
        case.check(cid)
        case.edit(cid)
    with recreate(secrets.token_hex(32)) as cid:
        code = docker("wait", cid, timeout=60)
        require(
            code not in {"0", "137"}
            and "Credential override conflicts with stored value" in messages(cid),
            "Conflicting signing key did not fail closed",
        )
    with recreate(secret) as cid:
        wait_ready(cid, HONCHO)
        case.check(cid, True)


def main():
    require(
        os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
        and not os.getenv("DOCKER_HOST")
        and not os.getenv("DOCKER_CONTEXT"),
        "Disposable hosted runner required",
    )
    app = os.environ["APP"]
    arch = {"x86_64": "amd64", "aarch64": "arm64"}[platform.machine()]
    require(
        app == HONCHO or (app == FAST and arch == "amd64"),
        "Unsupported settings replay",
    )
    image = docker("image", "inspect", "-f", "{{.Id}}", "settings:local")
    require(
        docker("image", "inspect", "-f", "{{.Architecture}}", image) == arch,
        "Native image required",
    )
    print("Settings candidate", app, arch, image, flush=True)
    with ExitStack() as stack:
        (fast if app == FAST else honcho)(image, stack)


if __name__ == "__main__":
    main()
