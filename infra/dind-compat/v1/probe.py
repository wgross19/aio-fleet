import json
import os
import re
import subprocess
import sys

import ssl
import urllib.parse
import uuid
from http.client import HTTPSConnection
from pathlib import Path

from gbrain_setup import home, sources, sql

if not __debug__:
    raise SystemExit(1)
mode = sys.argv[1]


def run(*a):
    p = subprocess.run(a, capture_output=True, text=True, timeout=120)
    if p.returncode:
        print(
            "exit",
            p.returncode,
            sorted(
                set(
                    re.findall(r"\b(?:[a-z]+_){1,5}[a-z]+\b", p.stderr + " " + p.stdout)
                    & set(
                        [
                            "recovery_required",
                            "ownership_reservation_missing",
                            "physical_root_directory_changed",
                            "invalid_params",
                            "writer_transfer_conflict",
                            "writer_admin_state_changed",
                            "git_push_unavailable",
                            "checkout_git_missing",
                            "git_branch_unborn",
                            "writer_registration_required",
                        ]
                    )
                )
            ),
        )
        raise RuntimeError()
    return p.stdout.strip()


def http(path, obj, token=None):
    auth = path == "/token"
    data = urllib.parse.urlencode(obj) if auth else json.dumps(obj)
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/x-www-form-urlencoded"
        if auth
        else "application/json",
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    c = HTTPSConnection(
        "127.0.0.1", 3132, context=ssl.create_default_context(cafile=ca), timeout=80
    )
    c.request("POST", path, data.encode(), headers)
    r = c.getresponse()
    raw = r.read()
    c.close()
    if path == "/mcp" and not token:
        assert r.status == 401
    if r.status not in (200, 202, 204):
        print("HTTP", path, r.status)
        raise ValueError()
    return raw


def rpc(token, method, **params):
    obj = {"jsonrpc": "2.0", "method": method, "params": params}
    if not method.startswith("notifications"):
        obj["id"] = 4
    raw = http("/mcp", obj, token)
    if "id" not in obj:
        return
    events = [json.loads(x[5:]) for x in raw.splitlines() if x.startswith(b"data:")]
    return next(x for x in events or [json.loads(raw)] if x.get("id") == 4)


def client(source, index, scope):
    path = home() / ("compat-note-" + str(index))
    if not path.exists():
        assert mode in ("write", "fresh")
        out = run(
            "gbrain",
            "auth",
            "register-client",
            path.name,
            "--grant-types",
            "client_credentials",
            "--scopes",
            scope,
            "--source",
            source,
            "--federated-read",
            source,
        )
        pair = {
            k: re.search("Client " + v + r":\s+(\S+)", out)[1]
            for k, v in [("client_id", "ID"), ("client_secret", "Secret")]
        }
        with path.open("x") as f:
            os.fchmod(f.fileno(), 0o600)
            json.dump(pair, f)
    pair = json.loads(path.read_text())
    token = json.loads(
        http("/token", dict(pair, grant_type="client_credentials", scope=scope))
    )["access_token"]
    assert "result" in rpc(
        token,
        "initialize",
        protocolVersion="2025-06-18",
        capabilities={},
        clientInfo={"name": "lab", "version": "1"},
    )
    rpc(token, "notifications/initialized")
    return token


def tool(tok, name, source, deny=False, **args):
    x = rpc(tok, "tools/call", name=name, arguments=dict(args, source_id=source))
    err = "error" in x or x.get("result", {}).get("isError", False)
    if bool(err) != deny:
        print(
            name,
            "error",
            bool(err),
            sorted(
                set(re.findall("[a-z]+_[a-z_]+", json.dumps(x)))
                & set(
                    [
                        "invalid_params",
                        "invalid_request",
                        "writer_registration_required",
                        "page_not_found",
                        "insufficient_scope",
                        "recovery_required",
                        "unknown_source",
                        "revision_conflict",
                        "forbidden",
                        "access_denied",
                        "permission_denied",
                        "expected_revision",
                        "write_claim_lost",
                        "source_not_allowed",
                    ]
                )
            ),
        )
        raise ValueError()
    return json.dumps(x)


def test(i, s):
    slug = "compat-note-" + str(i)
    body = "A peregrine falcon dives at high velocity over the salt marsh to capture migrating shorebirds. Coastal raptor migration survey."
    marker = "TidalFalcon" + str(i)
    doc = (
        "---\ntitle: "
        + marker
        + "\ntype: note\n---\n\n# "
        + marker
        + "\n\n"
        + body
        + "\n"
    )
    rw = client(s, i, "read write")
    read = client(s, i + 10, "read")
    print("OBS OAuth", i, flush=True)
    if mode in ("write", "fresh"):
        tool(
            read,
            "put_page",
            s,
            True,
            slug=slug + "-denied",
            content=doc,
            request_id=str(uuid.uuid4()),
        )
        if (
            sql(
                "select count(*) from pages where source_id=:'src' and slug=:'slug'",
                src=s,
                slug=slug,
            )
            == "0"
        ):
            tool(
                rw, "put_page", s, slug=slug, content=doc, request_id=str(uuid.uuid4())
            )
    for tok in (read, rw):
        assert marker in tool(tok, "get_page", s, slug=slug, include_content=True)
    root = next(x["local_path"] for x in sources() if x["id"] == s)
    assert marker in (Path(root) / (slug + ".md")).read_text()
    assert sql("select count(*) from pages where slug=:'x'", x=slug + "-denied") == "0"
    print("read disk scopes", i, flush=True)
    if mode in ("edit", "verify", "fresh"):

        def current():
            reply = json.loads(
                tool(read, "get_page", s, slug=slug, include_content=True)
            )["result"]
            return json.loads(reply["content"][0]["text"])

        prior = current()
        rev = prior["revision"]
        assert rev and marker in json.dumps(prior)
        tag = "RidgewatchConfirmed"
        if mode in ("edit", "fresh") and tag not in json.dumps(prior):
            tool(
                rw,
                "put_page",
                s,
                slug=slug,
                content=doc + tag + "\n",
                expected_revision=rev,
                request_id=str(uuid.uuid4()),
            )
            new = current()
            assert new["revision"] != rev and tag in json.dumps(new)
            tool(
                rw,
                "put_page",
                s,
                True,
                slug=slug,
                content=doc + "StaleOverwrite\n",
                expected_revision=rev,
                request_id=str(uuid.uuid4()),
            )
            assert current()["revision"] == new["revision"]
            print("OBS stale denied", i)
        assert (
            tag in json.dumps(current())
            and tag in (Path(root) / (slug + ".md")).read_text()
        )
        print("verified edit", i)


ca = sys.argv[2]
assert mode in ("write", "edit", "fresh", "verify")
try:
    http("/mcp", {})
except ValueError:
    pass
else:
    raise AssertionError("anonymous request accepted")
(row,) = [r for r in sources() if r.get("local_path") in ("/source/brain", "/my-brain")]
assert Path(row["local_path"]).samefile("/source/brain")
print("OBS source", mode, flush=True)
test(0, row["id"])
print("OBS tested", mode, flush=True)
