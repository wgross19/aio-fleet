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


def check_fast(cid, keys, port, legacy=False):
    url = f"http://127.0.0.1:{port}"
    for _ in range(40):
        try:
            if request(cid, url + "/health")[0] == 200:
                break
        except RuntimeError:
            pass
        if legacy and engine_refused(messages(cid)):
            print(
                "::warning::Saved engine strings refused. Remove both obsolete engine variables before recreating."
            )
            return
        time.sleep(1)
    else:
        raise RuntimeError("FastCRW startup not verified")
    if port != "3000":
        docker(
            "exec",
            cid,
            "sh",
            "-ec",
            "! curl -sS --max-time 3 http://127.0.0.1:3000/health",
        )
        print(
            "::warning::Custom internal port breaks the image health check. Restore 3000 and change only the host port."
        )
    for key in (None, "invalid-fixture", *keys):
        status, body = request(
            cid, url + "/v1/search", {"query": "orbital", "limit": 1}, token=key
        )
        if key not in keys:
            require(status == 401, "Expected protected search")
        else:
            require(
                status == 200
                and "OrbitalFixture572" in json.dumps(json.loads(body)["data"]),
                "Saved API key or local search failed",
            )
    print("Verified protected search with both saved keys on", port, flush=True)


def fast(image, stack):
    network = "settings-" + secrets.token_hex(10)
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
        "CRW_MEM_LIMIT": "2g",
        "CRW_AUTH__API_KEYS": ",".join(keys),
    }
    verify_history(FAST, saved)
    paths = volumes(stack, ("/config", "/data"))
    # First replay old defaults, isolate an edited port, then use current fields.
    for overrides in ({**ENGINE_DEFAULTS, PORT: "3000"}, {PORT: "3311"}, {}):
        env = {**saved, **overrides, "CRW_ALLOW_LOOPBACK_FOR_TESTS": "1"}
        with boot(image, network, paths, env) as cid:
            check_fast(
                cid,
                keys,
                overrides.get(PORT, "3000"),
                bool(ENGINE_DEFAULTS.keys() & overrides.keys()),
            )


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
