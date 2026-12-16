"""Four concurrent clients against disposable, digest-checked containers.

Elapsed times include Docker exec and the HTTP client. No production receipts.
"""

import json
import re
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from http.server import ThreadingHTTPServer

from capacity import REPEATS, run
from migration_replay import image, seed_brain
from stateful import (
    GBRAIN,
    HONCHO,
    ORIGIN,
    Brain,
    Memory,
    copy_restore,
    docker,
    request,
    require,
    rpc_result,
    volumes,
)

from aio_fleet.baselines import PATHS
from aio_fleet.fastcrw_probe import APP as FAST
from aio_fleet.fastcrw_probe import Fixture

CLIENTS = 4
REQUESTS = CLIENTS * REPEATS
PAGES = 4 * REQUESTS


def measure(check, elapsed):
    """Measure verified client operations. Refuse serial or partial observations."""
    windows = []
    spans = []

    def one(barrier, i):
        barrier.wait(timeout=20)
        start = time.monotonic_ns()
        check(i)
        return i, start, time.monotonic_ns()

    with ThreadPoolExecutor(max_workers=CLIENTS) as pool:
        for wave in range(REPEATS):
            batch = range(wave * CLIENTS, (wave + 1) * CLIENTS)
            barrier = threading.Barrier(CLIENTS)
            futures = [pool.submit(one, barrier, i) for i in batch]
            rows = [f.result(timeout=120) for f in futures]
            require([r[0] for r in rows] == list(batch), "Missing response")
            overlap = min(x[2] for x in rows) - max(x[1] for x in rows)
            require(overlap > 0, "Four client operations did not overlap")
            windows.append(overlap)
            spans.extend(end - start for _, start, end in rows)
            elapsed.append(
                round((max(x[2] for x in rows) - min(x[1] for x in rows)) / 1e6, 3)
            )
    require(len(spans) == REQUESTS and min(spans) > 0, "Incomplete timing record")
    return {"clients": CLIENTS, "overlap_ns": windows, "request_ns": spans}


def concurrent(app, arch, phase, config, records, check, elapsed):
    metrics = measure(check, elapsed)
    report = {
        **metrics,
        "app": app,
        "arch": arch,
        "phase": phase,
        "config": config,
        "records": records,
        "requests": REQUESTS,
        "errors": 0,
        "synthetic": True,
    }
    print("Client operations", json.dumps(report, sort_keys=True), flush=True)


def crawler(config, arch, stack):
    network = "fixture-" + secrets.token_hex(12)
    docker("network", "create", "--internal", network)
    stack.callback(docker, "network", "rm", network)
    gateway = docker(
        "network", "inspect", "-f", "{{(index .IPAM.Config 0).Gateway}}", network
    )
    server = stack.enter_context(ThreadingHTTPServer((gateway, 0), Fixture))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stack.callback(server.shutdown)
    origin = f"http://{gateway}:{server.server_port}"
    keys = [secrets.token_hex(24) for _ in range(2)]
    env = {
        "CRW_SEARCH__SEARXNG_URL": origin,
        "CRW_RENDERER__MODE": "lightpanda",
        "CRW_AUTH__API_KEYS": ",".join(keys),
        "CRW_ALLOW_LOOPBACK_FOR_TESTS": "1",
    }
    paths = volumes(stack, PATHS[FAST])
    api = "http://127.0.0.1:3000/v1/"

    def probe(cid, i):
        render = i % 2
        endpoint = "scrape" if render else "search"
        payload = (
            {
                "url": origin + "/article",
                "formats": ["markdown"],
                "renderJs": True,
                "waitFor": 250,
                "onlyMainContent": False,
            }
            if render
            else {"query": "orbital", "limit": 1}
        )
        code, body = request(cid, api + endpoint, payload, token=keys[(i // 2) % 2])
        require(code == 200, "Protected FastCRW HTTP failure")
        doc = json.loads(body)
        require(doc.get("success") is True, "FastCRW rejected a protected operation")
        value = doc["data"]["markdown"] if render else json.dumps(doc["data"])
        markers = (
            ["FlightMarker223", "DynamicMarker917"] if render else ["OrbitalFixture572"]
        )
        require(
            all(marker in value for marker in markers), "Incomplete crawler response"
        )

    for phase in ("install", "recreate"):
        with run(FAST, config, paths, env, network, [], phase) as (cid, times):
            if phase == "install":
                docker(
                    "exec",
                    cid,
                    "sh",
                    "-ec",
                    "echo proof >/config/marker; echo proof >/data/marker",
                )
            for path in PATHS[FAST]:
                require(
                    docker("exec", cid, "cat", path + "/marker") == "proof",
                    "Missing persistent marker",
                )
            require(
                request(cid, api + "search", {"query": "orbital", "limit": 1})[0]
                == 401,
                "Missing access control",
            )
            concurrent(FAST, arch, phase, config, 2, lambda i: probe(cid, i), times)


def populate(config, paths):
    seed_brain(config, paths)
    docker(
        "run",
        "--rm",
        "--network",
        "none",
        "--entrypoint",
        "sh",
        "--user",
        "99:100",
        "-v",
        paths["/source/brain"] + ":/source/brain",
        config,
        "-ec",
        r"""
        cd /source/brain
        i=0
        while test "$i" -lt "$1"; do
            slot=$(printf '%03d' "$i")
            printf '%s\n' '---' "title: Cabin $slot" 'type: note' '---' "# Cabin $slot" "WindowRecord$slot" >"notes/cabin-$slot.md"
            i=$((i+1))
        done
        git add notes
        git -c user.email=fixture@invalid.local -c user.name=fixture commit -qm notes
        """,
        "fixture",
        str(PAGES),
    )


def brain_probe(cid, case):
    count = docker(
        "exec",
        cid,
        "gosu",
        "postgres",
        "psql",
        "-AtqX",
        "-d",
        "gbrain",
        "-v",
        "ON_ERROR_STOP=1",
        "-c",
        "SELECT count(DISTINCT slug) FROM pages WHERE source_id='brain' AND slug ~ '^notes/cabin-[0-9]{3}$'",
    )
    require(count == str(PAGES), "Missing seeded pages")
    client, secret, _ = case.identity
    status, raw = request(
        cid,
        ORIGIN + "/token",
        {
            "grant_type": "client_credentials",
            "client_id": client,
            "client_secret": secret,
            "scope": "read",
        },
        form=True,
    )
    require(status == 200, "Read client authorization failed")
    token = json.loads(raw)["access_token"]
    require(bool(token), "Missing access token")
    init = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "fleet", "version": "1"},
        },
    }

    def send(body):
        return request(cid, ORIGIN + "/mcp", body, token=token)

    status, raw = send(init)
    require(
        status == 200 and "tools" in rpc_result(raw, 1)["capabilities"],
        "Initialization failed",
    )
    require(
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})[0]
        in (200, 202, 204),
        "Client not ready",
    )

    def check(i):
        slot = f"{i * 4:03d}"
        ident = i + 2
        body = {
            "jsonrpc": "2.0",
            "id": ident,
            "method": "tools/call",
            "params": {
                "name": "get_page",
                "arguments": {
                    "slug": "notes/cabin-" + slot,
                    "source_id": "brain",
                    "include_content": True,
                },
            },
        }
        status, raw = send(body)
        require(status == 200, "Page request failed")
        result = rpc_result(raw, ident)
        require(result.get("isError", False) is False, "Read tool failed")
        page = json.loads(result["content"][0]["text"])
        require(
            "WindowRecord" + slot in page["content"] and page["revision"],
            "Unexpected page contents",
        )

    return check


def messages(cid, case):
    text = [f"I prefer indigo813 for cabin {i:03d}." for i in range(REQUESTS)]
    keys = {}
    for offset in range(0, len(text), 8):
        payload = {
            "messages": [
                {"peer_id": "pilot", "content": t} for t in text[offset : offset + 8]
            ]
        }
        result = case.authenticated(cid, case.messages, payload)
        rows = result if isinstance(result, list) else result["messages"]
        for item in rows:
            key = item["id"]
            require(
                re.fullmatch("[a-zA-Z0-9_-]+", key) and key not in keys,
                "Invalid message identity",
            )
            keys[key] = item["content"]
    require(sorted(keys.values()) == sorted(text), "Message writes incomplete")
    return list(keys.items())


def memory_probe(cid, case, expected):
    def check(i):
        key, text = expected[i]
        result = case.authenticated(cid, case.messages + "/" + key)
        require(
            result["content"] == text and result["id"] == key, "Wrong message returned"
        )

    return check


def stateful(app, config, arch, stack):
    case = Brain() if app == GBRAIN else Memory(config, stack)
    env = {**case.env, "POSTGRES_PASSWORD": secrets.token_hex(24)}
    primary = volumes(stack, PATHS[app])
    recovery = volumes(stack, PATHS[app])
    staging = volumes(stack, ("/backups", "/restore"))
    all_names = [*primary.values(), *recovery.values(), *staging.values()]
    require(len(all_names) == len(set(all_names)), "Overlapping volumes")
    if app == GBRAIN:
        populate(config, primary)
    expected = []
    for phase in ("install", "restore", "recreate"):
        paths = {**primary, **staging} if phase == "install" else recovery
        with run(app, config, paths, env, case.network, case.extra, phase) as (
            cid,
            times,
        ):
            if phase == "install":
                case.seed(cid)
                if app == HONCHO:
                    expected = messages(cid, case)
            else:
                case.check(cid, phase == "recreate")
            if phase == "restore":
                case.edit(cid)
            probe = (
                brain_probe(cid, case)
                if app == GBRAIN
                else memory_probe(cid, case, expected)
            )
            concurrent(
                app,
                arch,
                phase,
                config,
                PAGES if app == GBRAIN else len(expected),
                probe,
                times,
            )
            case.check(cid, phase != "install")
            if phase == "install":
                for attempt in range(3):
                    try:
                        point = docker(
                            "exec", cid, "aio", "backup", "create", timeout=600
                        )
                        break
                    except RuntimeError as exc:
                        if "files changed" not in str(exc) or attempt == 2:
                            raise
                        time.sleep(10)
                require(
                    re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-manual", point),
                    "Invalid backup identifier",
                )
                for op in ("verify", "restore"):
                    docker("exec", cid, "aio", "backup", op, point, timeout=600)
        if phase == "install":
            copy_restore(config, app, point, staging["/restore"], recovery)


def exercise(app, arch, config):
    require(
        app in (GBRAIN, HONCHO, FAST) and (app != FAST or arch == "amd64"),
        "Unsupported image",
    )
    require(image(config, arch) == config, "Image moved")
    with ExitStack() as stack:
        if app == FAST:
            crawler(config, arch, stack)
        else:
            stateful(app, config, arch, stack)
