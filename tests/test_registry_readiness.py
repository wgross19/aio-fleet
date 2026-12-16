import io
import json
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import unquote

import pytest
import yaml

from aio_fleet import registry_readiness as r


class Response(io.BytesIO):
    def __init__(self, value, status=200):
        super().__init__(json.dumps(value).encode())
        self.status = status

    def getheader(self, name):
        return None


def test_observation_is_manual_and_unprivileged():
    doc = yaml.safe_load((Path(__file__).parents[1] / r.READINESS).read_text())
    assert doc[True] == {"workflow_dispatch": {}}
    assert doc["permissions"] == {
        "actions": "read",
        "contents": "read",
        "packages": "read",
    }
    (job,) = doc["jobs"].values()
    for key in ("permissions", "environment", "container", "services", "outputs"):
        assert key not in job
    assert "secrets." not in str(job)
    assert "refs/heads/main" in job["if"] and "github.run_attempt == 1" in job["if"]
    assert job["steps"][-1]["run"] == "python -P -m aio_fleet.registry_readiness"


@pytest.mark.parametrize(
    "host,app,tag,key",
    [
        (r.HOSTS[0], "aio-base", "latest", "secret"),
        ("example.org", "aio-base", "latest", "secret"),
        (r.HOSTS[1], "foreign", "latest", "secret"),
        (r.HOSTS[1], "aio-base", "unreviewed", None),
        (r.HOSTS[1], "aio-base", "latest", ""),
    ],
)
def test_reject_scope(monkeypatch, host, app, tag, key):
    monkeypatch.setattr(r, "_response", lambda *args: pytest.fail("network call"))
    with pytest.raises(r.Hold):
        r.pull(app, tag, host, key)


@pytest.mark.parametrize(
    "case", ["blocked", "mismatch", "redirect", "malformed", "different_baseline", None]
)
def test_read_scopes_and_redaction(monkeypatch, case):
    requests = []

    @contextmanager
    def response(host, method, path, headers):
        requests.append((host, method, path))
        assert method == "GET"
        if host == r.API:
            assert headers["Authorization"] == "Bearer workflow-secret"
            name = path.split("/")[-1]
            assert name in r.TARGETS
            yield Response(
                {
                    "name": name,
                    "visibility": "private" if name == "aio-base" else "public",
                    "package_type": "container",
                    "owner": {"login": "wgross19"},
                    "extra": "hidden",
                }
            )
        elif path.startswith("/token?"):
            assert host in ("auth.docker.io", "ghcr.io")
            assert unquote(path).endswith(":pull") and "push" not in path
            if headers:
                assert host == "ghcr.io" and headers["Authorization"].startswith(
                    "Basic "
                )
            if case == "redirect" and headers:
                yield Response("hidden", 302)
            elif case == "malformed" and headers:
                yield Response({"token": "hidden\n"})
            else:
                yield Response({"token": "limited" if headers else "anonymous"})
        else:
            assert host in r.HOSTS
            assert path.startswith("/v2/") and "/manifests/" in path
            token = headers["Authorization"]
            assert token in ("Bearer anonymous", "Bearer limited")
            if case == "blocked" and host == r.HOSTS[1] and token == "Bearer anonymous":
                yield Response({"content": "hidden"}, 403)
            elif case == "mismatch" and token == "Bearer limited":
                yield Response({"schemaVersion": 2, "different": "hidden"})
            else:
                yield Response({"schemaVersion": 2})

    monkeypatch.setattr(r, "_response", response)
    expected = r.digest(Response({"schemaVersion": 2}).read())
    if case != "different_baseline":
        monkeypatch.setattr(r, "PREVIOUS", expected)
    doc = r.observe("workflow-secret")
    assert len(doc["targets"]) == 5 and doc["write_access"] == "untested"
    for key, row in doc["targets"].items():
        assert row["public_metadata"] == (not key.startswith("aio-base:"))
        assert row["fleet_read"] == (case not in ("malformed", "redirect"))
        ok = case in (None, "different_baseline") and row["public_metadata"]
        assert row["result"] == ("reads-verified" if ok else "hold")
        if not row["identical"] or not row["public_metadata"]:
            assert row["public_digest"] is None
    assert all(s not in str(doc) for s in ("workflow-secret", "limited", "hidden"))
    assert len(requests) == (29 if case in ("malformed", "redirect") else 34)


def test_identity_before_access(monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "test")
    monkeypatch.setattr(r, "check_root", lambda: None)
    monkeypatch.setattr(r, "observe", lambda *args: pytest.fail("registry access"))

    def fail(workflow, env, read):
        assert workflow == r.READINESS
        read(
            "https://api.github.com.evil.example/repos/wgross19/aio-fleet/actions/runs/1"
        )

    monkeypatch.setattr(r, "check_context", fail)
    with pytest.raises(r.Hold, match="Unapproved"):
        r.main()


@pytest.mark.parametrize("owner", [None, {"login": "other"}, {"login": "wgross19"}])
def test_visibility_and_pinned_base_are_separate_checks(monkeypatch, owner):
    monkeypatch.setattr(
        r,
        "github",
        lambda path, *_: {
            "name": path.rsplit("/", 1)[1],
            "package_type": "container",
            "visibility": "public",
            "owner": owner,
        },
    )
    monkeypatch.setattr(r, "pull", lambda *args: r.PREVIOUS)
    visible = owner == {"login": "wgross19"}
    for row in r.observe("fixture")["targets"].values():
        assert row["public_digest"] == (r.PREVIOUS if visible else None)
        assert row["result"] == ("reads-verified" if visible else "hold")
    monkeypatch.setattr(r, "pull", lambda *args: r.digest(b"different"))
    assert r.observe("fixture")["targets"]["aio-base:latest"]["result"] == "hold"
