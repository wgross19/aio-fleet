"""Offline amd64 rehearsal. No registry credentials and no public tag writes."""

import json
import secrets
import threading
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from aio_fleet.baselines import docker, sample

PRIOR = {
    "v0.49.3 (November manual publish)": "sha256:581d08619b13e0b716dace5d9c85660ac2c49252b480c5fb08b6b0ff24e4ce33",
    "v0.39.1-aio.1": "sha256:2893db5f215f8b8344a75a398ddc27d5798b7e58d3c126eaf7cc70737335d718",
    "v0.37.2-aio.1": "sha256:d2b631eb17ad13a2a09bd31200c323498400ed8570700dbad4ebbf684f108e0c",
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


def verify(name, url):
    for endpoint, request, markers in [
        ("search", {"query": "orbital", "limit": 1}, ["OrbitalFixture572"]),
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
    ]:
        print(f"Checking {endpoint}", flush=True)
        raw = docker(
            "exec",
            name,
            "curl",
            "--max-time",
            "60",
            "-sS",
            "-H",
            "Content-Type: application/json",
            "-d",
            json.dumps(request),
            "http://127.0.0.1:3000/v1/" + endpoint,
        )
        doc = json.loads(raw)
        if doc.get("success") is not True:
            raise RuntimeError(endpoint + " did not succeed")
        data = doc["data"]
        result = data["markdown"] if endpoint == "scrape" else json.dumps(data)
        for marker in markers:
            if marker not in result:
                raise RuntimeError("Missing fixture result " + marker)


def exercise(candidate, version, ref):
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
            "CRW_SEARCH__SEARXNG_URL=" + url,
            "-e",
            "CRW_RENDERER__MODE=lightpanda",
            # Upstream's explicit integration-test mode. This isolated network
            # contains only the test fixture. No ports are published to the host.
            "-e",
            "CRW_ALLOW_LOOPBACK_FOR_TESTS=1",
        ]
        for path in ("/config", "/data"):
            volume = docker("volume", "create", key + path[1:])
            stack.callback(docker, "volume", "rm", volume)
            args.extend(["-v", volume + ":" + path])
        if ref:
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
                if phase != "install":
                    expected = "after" if phase == "recreate" else "before"
                    for path in ("/config/proof", "/data/proof"):
                        if docker("exec", key, "cat", path) != expected:
                            raise RuntimeError("Storage continuity failed")
                docker("exec", key, "aio", "doctor", "--json")
                verify(key, url)
                print("after workload", sample(key, APP), flush=True)
                docker(
                    "exec",
                    key,
                    "sh",
                    "-ec",
                    "echo after >/config/proof; echo after >/data/proof",
                )
                docker("stop", key)


def main():
    candidate = docker("image", "inspect", "-f", "{{.Id}}", "rehearsal:local")
    print("Local image config ID", candidate, flush=True)
    failures = []
    for version, digest in [("clean", None), *PRIOR.items()]:
        try:
            exercise(
                candidate, version, "dub19/fastcrw-aio@" + digest if digest else None
            )
        except Exception as exc:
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
