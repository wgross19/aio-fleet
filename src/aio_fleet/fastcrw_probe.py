"""Offline amd64 rehearsal. No registry credentials and no public tag writes."""

import json
import os
import secrets
import subprocess
import tempfile
import threading
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from aio_fleet.baselines import docker, sample

PRIOR = {
    "v0.49.3 (November manual publish)": "sha256:581d08619b13e0b716dace5d9c85660ac2c49252b480c5fb08b6b0ff24e4ce33",
    "v0.39.1-aio.1": "sha256:2893db5f215f8b8344a75a398ddc27d5798b7e58d3c126eaf7cc70737335d718",
    "v0.37.2-aio.1": "sha256:d2b631eb17ad13a2a09bd31200c323498400ed8570700dbad4ebbf684f108e0c",
    # Additional published manifests, including SHA-only builds. Never infer
    # the missing v0.31.0-aio.1 image from the GitHub release tag.
    "v0.49.0 (sha-d3c6fc3)": "sha256:f6bbc73f968a336fdc91fc55198b5d98ef9f08956afdf0181727436e31ea2790",
    "v0.39.1 (sha-76a9a13)": "sha256:8fc6711b9fdb0f36f47d56887b73e3ee4db2ba0dcd50c453c27b451b4b740387",
    "v0.33.0-aio.1": "sha256:9b91c6b7c616ea5da1a9e8be1563914e595a0fc6bf7a792f71590087b1cf6e49",
    "v0.31.0 (sha-3827360)": "sha256:d88d6a5ed04568d20e0749ce4ad5de11d57a939ccb622b18e27b871388bbcb06",
    "v0.31.0 (sha-f23aca2)": "sha256:06761397165ec6e2c880705075f09f7e6620d0964ff4acf81a2f15fcdc4ad3fa",
}
APP = "fastcrw-aio"


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        query = urlsplit(self.path)
        if query.path == "/search" and parse_qs(query.query).get("q") == ["orbital"]:
            kind = "application/json"
            body = json.dumps(
                {
                    "query": "orbital",
                    "number_of_results": 1,
                    "results": [
                        {
                            "url": "https://example.org/orbital",
                            "title": "OrbitalFixture572",
                            "content": "Controlled search response for orbital mechanics.",
                            "engine": "bing",
                            "engines": ["bing"],
                            "score": 1.0,
                            "category": "general",
                            "positions": [1],
                        }
                    ],
                    "infoboxes": [],
                    "answers": [],
                    "suggestions": [],
                    "corrections": [],
                    "unresponsive_engines": [],
                }
            )
        elif query.path == "/article":
            kind = "text/html"
            body = (
                "<!doctype html><html><head><title>Flight log</title></head>"
                "<body><main><article><h1>FlightMarker223</h1><p>"
                + "The crew inspected the vehicle before leaving the hangar. "
                * 20
                + "</p><p id='result'>waiting</p></article></main>"
                "<script>document.getElementById('result').textContent="
                "['Dynamic','Marker','917'].join('')</script></body></html>"
            )
        else:
            self.send_error(404)
            return
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


MCP_VERSION = "2025-06-18"


def matches_search(result):
    """REST and MCP both return the flat search envelope for this fixture."""
    if not isinstance(result, dict) or result.get("success") is not True:
        return False
    data = result.get("data")
    rows = data.get("results") if isinstance(data, dict) else None
    return isinstance(rows, list) and any(
        isinstance(row, dict)
        and row.get("title") == "OrbitalFixture572"
        and row.get("url") == "https://example.org/orbital"
        for row in rows
    )


def matches_fixture(endpoint, result, markers):
    if endpoint == "search":
        return matches_search(result)
    markdown = result.get("markdown") if isinstance(result, dict) else None
    return isinstance(markdown, str) and all(marker in markdown for marker in markers)


def rpc(name, method, params, request_id=None, *, auth=()):
    message = {"jsonrpc": "2.0", "method": method, "params": params}
    if request_id is not None:
        message["id"] = request_id
    response = docker(
        "exec",
        name,
        "curl",
        "--max-time",
        "60",
        "--max-filesize",
        "1048576",
        "-sS",
        "-H",
        "Content-Type: application/json",
        "-H",
        "Accept: application/json, text/event-stream",
        "-H",
        "MCP-Protocol-Version: " + MCP_VERSION,
        *auth,
        "--write-out",
        r"\n%{http_code}",
        "-d",
        json.dumps(message),
        "http://127.0.0.1:3000/mcp",
    )
    if request_id is None:
        if response.strip() != "202":
            raise RuntimeError("MCP notification rejected")
        return
    body, _, status = response.rpartition("\n")
    if status != "200":
        raise RuntimeError("MCP HTTP request failed")
    doc = json.loads(body)
    if (
        not isinstance(doc, dict)
        or doc.get("jsonrpc") != "2.0"
        or type(doc.get("id")) is not int
        or doc["id"] != request_id
        or "error" in doc
        or not isinstance(doc.get("result"), dict)
    ):
        raise RuntimeError("Invalid MCP response")
    return doc["result"]


def verify_mcp(name, workloads, *, auth=()):
    hello = rpc(
        name,
        "initialize",
        {
            "protocolVersion": MCP_VERSION,
            "clientInfo": {"name": "aio-fleet", "version": "1.0"},
            "capabilities": {},
        },
        1,
        auth=auth,
    )
    if hello.get("protocolVersion") != MCP_VERSION or not isinstance(
        hello.get("capabilities", {}).get("tools"), dict
    ):
        raise RuntimeError("Incompatible MCP server")
    rpc(name, "notifications/initialized", {}, auth=auth)
    tools = rpc(name, "tools/list", {}, 2, auth=auth)["tools"]
    names = [tool["name"] for tool in tools]
    for ident, (endpoint, request, markers) in enumerate(workloads, start=3):
        tool = "crw_" + endpoint
        if names.count(tool) != 1:
            raise RuntimeError("Missing or ambiguous MCP tool " + tool)
        result = rpc(
            name, "tools/call", {"name": tool, "arguments": request}, ident, auth=auth
        )
        # This server sends a JSON text block for both tools. Only tools
        # with an output schema promise a second, structured representation.
        descriptor = tools[names.index(tool)]
        blocks = result.get("content", [])
        if (
            result.get("isError", False) is not False
            or not isinstance(blocks, list)
            or len(blocks) != 1
            or blocks[0].get("type") != "text"
            or not isinstance(blocks[0].get("text"), str)
        ):
            raise RuntimeError("MCP tool failed " + tool)
        try:
            data = json.loads(blocks[0]["text"])
        except ValueError:
            raise RuntimeError("Invalid MCP text result " + tool) from None
        if (
            not isinstance(data, dict)
            or data.get("success", True) is not True
            or (
                tool == "crw_search"
                and not isinstance(descriptor.get("outputSchema"), dict)
            )
            or (
                ("outputSchema" in descriptor or "structuredContent" in result)
                and result.get("structuredContent") != data
            )
        ):
            raise RuntimeError("Inconsistent MCP tool result " + tool)
        if not matches_fixture(endpoint, data, markers):
            raise RuntimeError("Unexpected MCP fixture result " + tool)
        print("Verified MCP", tool, flush=True)


def verify_keyed(name, api_key, workloads):
    # Only this disposable, isolated instance uses the generated test key.
    def post(item, token):
        endpoint, request, _ = item
        auth = ["-H", "Authorization: Bearer " + token] if token else []
        raw = docker(
            "exec",
            name,
            "curl",
            "--max-time",
            "60",
            "--max-filesize",
            "1048576",
            "-sS",
            "-H",
            "Content-Type: application/json",
            *auth,
            "--write-out",
            r"\n%{http_code}",
            "-d",
            json.dumps(request),
            "http://127.0.0.1:3000/v1/" + endpoint,
        )
        body, _, status = raw.rpartition("\n")
        return status, body

    search, scrape = workloads
    for token in (None, "invalid-fixture"):
        if post(scrape, token)[0] != "401":
            raise RuntimeError("Expected protected REST endpoint")
    status, body = post(search, api_key)
    disabled = json.loads(body)
    if (
        status != "503"
        or disabled.get("success") is not False
        or disabled.get("errorCode") != "search_disabled"
    ):
        raise RuntimeError("Expected missing search provider")
    status, body = post(scrape, api_key)
    result = json.loads(body)
    if (
        status != "200"
        or result.get("success") is not True
        or not matches_fixture("scrape", result["data"], scrape[2])
    ):
        raise RuntimeError("Authenticated scrape failed without search")
    print("Verified API key enforcement and rendering without search", flush=True)


def verify(name, url, *, api_key=None, saved_key=None):
    workloads = [
        ("search", {"query": "orbital", "limit": 1}, []),
        (
            "scrape",
            {
                "url": url + "/article",
                "formats": ["markdown"],
                "renderJs": True,
                "waitFor": 250,
                "onlyMainContent": False,
            },
            ["FlightMarker223", "DynamicMarker917"],
        ),
    ]
    if api_key:
        return verify_keyed(name, api_key, workloads)
    auth = ("-H", "Authorization: Bearer " + saved_key) if saved_key else ()
    for endpoint, request, markers in workloads:
        print(f"Checking {endpoint}", flush=True)
        raw = docker(
            "exec",
            name,
            "curl",
            "--max-time",
            "60",
            "--max-filesize",
            "1048576",
            "-fsS",
            "-H",
            "Content-Type: application/json",
            *auth,
            "-d",
            json.dumps(request),
            "http://127.0.0.1:3000/v1/" + endpoint,
        )
        doc = json.loads(raw)
        if doc.get("success") is not True:
            raise RuntimeError(endpoint + " did not succeed")
        result = doc["data"] if endpoint == "scrape" else doc
        if not matches_fixture(endpoint, result, markers):
            raise RuntimeError("Missing fixture result for " + endpoint)

    verify_mcp(name, workloads, auth=auth)
    static = docker(
        "exec",
        name,
        "curl",
        "-q",
        "-fsS",
        "--max-time",
        "30",
        "--max-filesize",
        "1048576",
        "-H",
        "Content-Type: application/json",
        *auth,
        "-d",
        json.dumps(dict(workloads[1][1], renderJs=False, waitFor=0)),
        "http://127.0.0.1:3000/v1/scrape",
    )
    result = json.loads(static)
    markdown = result["data"]["markdown"]
    if (
        result.get("success") is not True
        or not isinstance(markdown, str)
        or "FlightMarker223" not in markdown
        or "DynamicMarker917" in markdown
    ):
        raise RuntimeError("Unexpected static article result")


def protected_search(name, keys):
    """Check the same two synthetic credentials before and after replacement."""
    for key in (None, "invalid-fixture", *keys):
        auth = ("-H", "Authorization: Bearer " + key) if key else ()
        raw = docker(
            "exec",
            name,
            "curl",
            "-q",
            "-sS",
            "--max-time",
            "30",
            "--max-filesize",
            "1048576",
            *auth,
            "-H",
            "Content-Type: application/json",
            "-d",
            '{"query":"orbital","limit":1}',
            "-w",
            r"\n%{http_code}",
            "http://127.0.0.1:3000/v1/search",
        )
        body, _, code = raw.rpartition("\n")
        if key not in keys:
            if code != "401":
                raise RuntimeError("Search accepted a missing or invalid key")
            continue
        if code != "200":
            raise RuntimeError("Saved search key failed")
        if not matches_search(json.loads(body)):
            raise RuntimeError("External search fixture mismatch")


def check_volumes(mounts):
    volumes = [m for m in mounts if m["Destination"] in ("/config", "/data")]
    if (
        len(volumes) != 2
        or {m["Destination"] for m in volumes} != {"/config", "/data"}
        or any(m["Type"] != "volume" or not m.get("Name") for m in volumes)
        or len({m["Name"] for m in volumes}) != 2
    ):
        raise RuntimeError("Expected separate Docker volumes at both paths")


def restore_fixture(source, candidate):
    # Only this disposable runner creates bind targets. Never accept user paths.
    if os.getenv("RUNNER_ENVIRONMENT") != "github-hosted" or os.getenv("DOCKER_HOST"):
        raise RuntimeError("Local hosted runner required")
    check_volumes(json.loads(docker("inspect", "-f", "{{json .Mounts}}", source)))
    root = tempfile.mkdtemp(prefix="legacy-", dir=os.environ["RUNNER_TEMP"])
    # Preserve the original stopped container for a separate rollback check.
    # The ephemeral runner discards the root-owned copy with the VM.
    docker(
        "run",
        "--rm",
        "--network",
        "none",
        "--read-only",
        "--volumes-from",
        source + ":ro",
        "--mount",
        f"type=bind,src={root},dst=/restore",
        "--entrypoint",
        "/bin/sh",
        candidate,
        "-ec",
        """
        test -z "$(ls -A /restore)"
        cp -a /config /data /restore/
        for p in config data; do
            test "$(cat /restore/$p/.probe)" = "$p-original"
            test "$(stat -c '%u:%g:%a' /$p/.probe)" = "$(stat -c '%u:%g:%a' /restore/$p/.probe)"
        done
        """,
    )
    return [
        "--mount",
        f"type=bind,src={root}/config,dst=/config",
        "--mount",
        f"type=bind,src={root}/data,dst=/data",
    ]


def exercise(candidate, version, ref, *, legacy=False, keyed=False):
    with ExitStack() as stack:
        key = "trial-" + secrets.token_hex(8)
        docker("network", "create", "--internal", key)
        stack.callback(docker, "network", "rm", key)
        gateway = docker(
            "network", "inspect", "-f", "{{(index .IPAM.Config 0).Gateway}}", key
        )
        server = stack.enter_context(ThreadingHTTPServer((gateway, 0), Fixture))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.shutdown)
        url = f"http://{gateway}:{server.server_port}"
        api_key = secrets.token_hex(24) if keyed else None
        args = [
            "--network",
            key,
            "--cpus",
            "2",
            "--memory",
            "3g",
            "--memory-swap",
            "3g",
            "-e",
            "CRW_AUTH__API_KEYS=" + api_key
            if api_key
            else "CRW_SEARCH__SEARXNG_URL=" + url,
            "-e",
            "CRW_RENDERER__MODE=lightpanda",
            # Upstream's explicit integration-test mode. This isolated network
            # contains only the test fixture. No ports are published to the host.
            "-e",
            "CRW_ALLOW_LOOPBACK_FOR_TESTS=1",
        ]
        if legacy:
            keys = [secrets.token_hex(24) for _ in range(2)]
            args.extend(["-e", "CRW_AUTH__API_KEYS=" + ",".join(keys)])
        if not legacy:
            for path in ("/config", "/data"):
                volume = docker("volume", "create", key + path[1:])
                stack.callback(docker, "volume", "rm", volume)
                args.extend(["-v", volume + ":" + path])
        if legacy:
            old_name = key + "-old"
            docker("pull", ref, timeout=600)
            docker("run", "-d", "--name", old_name, *args, ref)
            stack.callback(docker, "rm", "-fv", old_name)
            print(version, "unmapped", sample(old_name, APP), flush=True)
            protected_search(old_name, keys)
            docker(
                "exec",
                old_name,
                "sh",
                "-ec",
                """umask 077
                for p in config data; do
                    echo "$p-original" > /$p/.probe
                    chown 1234:1235 /$p/.probe
                    chmod 640 /$p/.probe
                    echo before > /$p/proof
                done""",
            )
            docker("stop", old_name)
            args.extend(restore_fixture(old_name, candidate))
        elif ref:
            docker("pull", ref, timeout=600)
            with ExitStack() as old:
                docker("run", "-d", "--name", key, *args, ref)
                old.callback(docker, "rm", "-fv", key)
                print(version, sample(key, APP), flush=True)
                docker(
                    "exec",
                    key,
                    "sh",
                    "-ec",
                    "echo before >/config/proof; echo before >/data/proof",
                )
                docker("stop", key)
        for phase in ("install" if not ref else "upgrade", "recreate"):
            with ExitStack() as current:
                docker("run", "-d", "--name", key, *args, candidate)
                current.callback(docker, "rm", "-fv", key)
                print(version, phase, sample(key, APP), flush=True)
                if legacy:
                    docker(
                        "exec",
                        key,
                        "sh",
                        "-ec",
                        """for p in config data; do
                            test "$(cat /$p/.probe)" = "$p-original"
                            test "$(stat -c '%u:%g:%a' /$p/.probe)" = "1234:1235:640"
                        done""",
                    )
                if phase != "install":
                    expected = "after" if phase == "recreate" else "before"
                    for path in ("/config/proof", "/data/proof"):
                        if docker("exec", key, "cat", path) != expected:
                            raise RuntimeError("Storage continuity failed")
                docker("exec", key, "aio", "doctor", "--json")
                if legacy:
                    protected_search(key, keys)
                verify(key, url, api_key=api_key, saved_key=keys[0] if legacy else None)
                print("after workload", sample(key, APP), flush=True)
                docker(
                    "exec",
                    key,
                    "sh",
                    "-ec",
                    "echo after >/config/proof; echo after >/data/proof",
                )
                docker("stop", key)
        if legacy:
            docker("start", old_name)
            print(version, "rollback", sample(old_name, APP), flush=True)
            protected_search(old_name, keys)
            docker(
                "exec",
                old_name,
                "sh",
                "-ec",
                """for p in config data; do
                    test "$(cat /$p/.probe)" = "$p-original"
                    test "$(stat -c '%u:%g:%a' /$p/.probe)" = "1234:1235:640"
                    test "$(cat /$p/proof)" = before
                done""",
            )
            print(
                "Verified anonymous volume recovery and rollback", version, flush=True
            )


def main():
    candidate = docker("image", "inspect", "-f", "{{.Id}}", "rehearsal:local")
    print("Local image config ID", candidate, flush=True)
    failures = []
    cases = [("clean", None, False), ("keyed", None, False)]
    cases.extend((v, d, legacy) for v, d in PRIOR.items() for legacy in (False, True))
    for version, digest, legacy in cases:
        if legacy:
            version += " (anonymous)"
        try:
            exercise(
                candidate,
                version,
                "dub19/fastcrw-aio@" + digest if digest else None,
                legacy=legacy,
                keyed=version == "keyed",
            )
        except (
            RuntimeError,
            OSError,
            ValueError,
            KeyError,
            subprocess.TimeoutExpired,
        ) as exc:
            print(
                version,
                type(exc).__name__,
                str(exc) if type(exc) is RuntimeError else "failed",
                flush=True,
            )
            failures.append(version)
    if failures:
        raise RuntimeError("Unqualified paths " + ", ".join(failures))


if __name__ == "__main__":
    main()
