import base64
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml

from aio_fleet import publisher_probe as p


def test_trusted_manual_only():
    path = Path(__file__).parents[1] / ".github/workflows/publisher-probe.yml"
    text = path.read_text()
    flow = yaml.safe_load(text)
    assert list(flow[True]) == ["workflow_dispatch"]
    assert flow["permissions"] == {"contents": "read"}
    job = flow["jobs"]["verify"]
    assert job["environment"] == "registry-publish"
    assert "refs/heads/main" in job["if"] and "wgross19/aio-fleet" in job["if"]
    checkout, guard, verify = job["steps"]
    assert checkout["with"]["persist-credentials"] is False
    assert checkout["with"]["sparse-checkout"].splitlines() == [
        "src/aio_fleet/publisher_probe.py",
        ".github/scripts/require-current-publisher.sh",
    ]
    assert guard == {
        "name": "Require current Fleet main after review",
        "run": "bash .github/scripts/require-current-publisher.sh",
    }
    assert "secrets.DOCKERHUB_" not in text and "github.token" not in text
    assert (
        text.count("secrets.") == 2
        and "FLEET_DOCKERHUB_TOKEN" in verify["env"]["PUBLISHER_TOKEN"]
    )
    assert " -I -B " in verify["run"]


@pytest.mark.parametrize(
    "user", ["other", "", "../x", "other/image", "User", "bad:id", "test\n"]
)
def test_require_dub19(monkeypatch, user):
    monkeypatch.setattr(p, "hub", lambda *a, **k: pytest.fail("unexpected network"))
    with pytest.raises(ValueError):
        p.probe("private", user, "fixture")


def test_refuses_local_execution(monkeypatch):
    monkeypatch.delenv("GITHUB_WORKFLOW_REF", raising=False)
    with pytest.raises(SystemExit, match="Protected"):
        p.main()


def mock_hub(monkeypatch, **changes):
    calls = []

    def request(path, *, login=None, bearer=None):
        if path == "/v2/auth/token":
            assert login == {"identifier": "dub19", "secret": "dummy"}
            return {"access_token": "example"}
        assert bearer == "example"
        if path == "/v2/user/":
            return {"username": "dub19"}
        owner, _, name = path.split("/")[-3:]
        calls.append((owner, name))
        return {
            "name": name,
            "namespace": owner,
            "is_private": name == p.SCRATCH,
            "permissions": {"read": True, "write": True, "admin": name == p.SCRATCH},
            **changes,
        }

    monkeypatch.setattr(p, "hub", request)
    return calls


@pytest.mark.parametrize(
    "change",
    [
        {"is_private": False},
        {"name": "not-scratch"},
        {"namespace": "other"},
        {"permissions": {"read": True, "write": False}},
    ],
)
def test_private_required_before_login(monkeypatch, change):
    mock_hub(monkeypatch, **change)
    monkeypatch.setattr(
        p, "scoped_token", lambda *a: pytest.fail("unexpected exchange")
    )
    with pytest.raises(ValueError):
        p.probe("private", "dub19", "dummy")


def test_only_scratch(monkeypatch, capsys):
    calls = mock_hub(monkeypatch)
    seen = []

    def copy(root, ref, grant):
        assert ref.startswith("dub19/aio-fleet-rehearsal:probe-")
        assert grant == "limited"
        seen.append(root)
        return "sha256:example"

    def issue(repo, token):
        assert repo == p.SCRATCH and token == "dummy"
        return "limited"

    monkeypatch.setattr(p, "scoped_token", issue)
    monkeypatch.setattr(p, "copy_check", copy)
    p.probe("private", "dub19", "dummy")
    assert len(seen) == 1 and not seen[0].exists()
    assert calls == [("dub19", p.SCRATCH)] * 3
    output = capsys.readouterr().out
    assert "dummy" not in output and "limited" not in output


def test_mismatched_identity(monkeypatch):
    monkeypatch.setattr(
        p, "hub", lambda *a, **k: {"access_token": "session", "username": "other"}
    )
    with pytest.raises(ValueError, match="identity"):
        p.probe("private", "dub19", "dummy")


@pytest.mark.parametrize("admin", [True, False])
def test_grants_never_write(monkeypatch, admin):
    calls = mock_hub(
        monkeypatch, permissions={"read": True, "write": True, "admin": admin}
    )
    issued = []
    monkeypatch.setattr(p, "scoped_token", lambda repo, token: issued.append(repo))
    monkeypatch.setattr(p, "copy_check", lambda *a: pytest.fail("unexpected write"))
    p.probe("grants", "dub19", "dummy")
    assert issued == ["aio-base", "fastcrw-aio", "gbrain-aio", "honcho-aio"]
    assert calls == [("dub19", repo) for repo in issued]


@pytest.mark.parametrize(
    "fault",
    [
        "delete",
        "short",
        "old",
        "long",
        "repo",
        "multi",
        "issuer",
        "audience",
        "missing",
        "anonymous",
        "bad",
        None,
    ],
)
def test_grant(monkeypatch, fault):
    repo = "dub19/aio-fleet-rehearsal"
    allowed = {"type": "repository", "name": repo, "actions": ["push", "pull"]}
    claims = {
        "iss": "auth.docker.io",
        "aud": "registry.docker.io",
        "sub": "fixture",
        "iat": 1000,
        "exp": 1300,
        "access": [allowed],
    }
    monkeypatch.setattr(p.time, "time", lambda: 1000)
    if fault == "delete":
        allowed["actions"].append("delete")
    if fault == "short":
        claims["exp"] = 1010
    if fault == "old":
        claims["iat"] = 100
    if fault == "long":
        claims["exp"] = 9000
    if fault == "repo":
        allowed["name"] = "dub19/aio-base"
    if fault == "multi":
        claims["access"].append(allowed)
    if fault == "issuer":
        claims["iss"] = "other"
    if fault == "audience":
        claims["aud"] = "other"
    if fault == "missing":
        allowed["actions"] = ["pull"]
    if fault == "anonymous":
        claims["sub"] = ""
    encoded = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    jwt = "broken" if fault == "bad" else "header." + encoded + ".sig"

    class Mock:
        status = 200

        def __init__(self, host, timeout):
            assert host == "auth.docker.io"

        def request(self, method, path, headers):
            assert method == "GET" and urlsplit(path).path == "/token"
            assert parse_qs(urlsplit(path).query) == {
                "service": ["registry.docker.io"],
                "scope": [f"repository:{repo}:pull,push"],
            }
            assert headers["Authorization"].startswith("Basic ")

        def getresponse(self):
            return self

        def read(self, n):
            return json.dumps({"token": jwt}).encode()

        def close(self):
            pass

    monkeypatch.setattr(p.http.client, "HTTPSConnection", Mock)
    if fault:
        with pytest.raises(ValueError):
            p.scoped_token(p.SCRATCH, "dummy")
    else:
        assert p.scoped_token(p.SCRATCH, "dummy") == jwt


@pytest.mark.parametrize(
    "location",
    [
        "https://other.example/upload",
        "/v2/dub19/aio-base/blobs/uploads/abc",
        "/v2/dub19/aio-fleet-rehearsal/blobs/uploads/abc?digest=123",
        "http://registry-1.docker.io/v2/dub19/aio-fleet-rehearsal/blobs/uploads/abc",
    ],
)
def test_upload_location_restricted(monkeypatch, tmp_path, location):
    def request(conn, method, path, headers, *args):
        assert method == "POST" and headers == {"Authorization": "Bearer grant"}
        return 202, location, b""

    monkeypatch.setattr(p, "exchange", request)
    with pytest.raises(ValueError, match="location"):
        p.copy_check(tmp_path, "dub19/aio-fleet-rehearsal:probe-" + "a" * 32, "grant")


@pytest.mark.parametrize(
    "ref",
    [
        "other/aio-fleet-rehearsal:probe-" + "a" * 32,
        "dub19/aio-base:probe-" + "a" * 32,
        "dub19/aio-fleet-rehearsal:latest",
        "test/fastcrw-aio:probe-" + "a" * 32,
        "test/aio-fleet-rehearsal:latest",
    ],
)
def test_no_other_destination(tmp_path, ref):
    for local in [False, True]:
        with pytest.raises(ValueError):
            p.copy_check(tmp_path, ref, "limited", loopback=local)


if os.getenv("AIO_LOOPBACK_REGISTRIES") == "1":

    def test_copy_real_manifest(tmp_path):
        digest = p.copy_check(
            tmp_path, "127.0.0.1:5111/factory/identity:trial", None, loopback=True
        )
        assert digest == "sha256:" + p.sha(
            (tmp_path / "source" / "manifest.json").read_bytes()
        )


@pytest.mark.parametrize(
    "field",
    [
        "GITHUB_RUN_ATTEMPT",
        "GITHUB_REF_PROTECTED",
        "GITHUB_ACTOR",
        "GITHUB_TRIGGERING_ACTOR",
        None,
    ],
)
def test_probe_only_after_owner_dispatch(monkeypatch, field):
    for key, value in {
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_WORKFLOW_REF": p.WORKFLOW,
        "RUNNER_ENVIRONMENT": "github-hosted",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_REF_PROTECTED": "true",
        "GITHUB_ACTOR": "wgross19",
        "GITHUB_TRIGGERING_ACTOR": "wgross19",
        "PROBE_MODE": "grants",
        "PUBLISHER_ID": "dub19",
        "PUBLISHER_TOKEN": "example",
    }.items():
        monkeypatch.setenv(key, value)
    calls = []
    monkeypatch.setattr(p, "probe", lambda *args: calls.append(args))
    if field:
        monkeypatch.setenv(field, "other")
        with pytest.raises(SystemExit, match="Protected"):
            p.main()
        assert not calls
    else:
        p.main()
        assert calls == [("grants", "dub19", "example")]
