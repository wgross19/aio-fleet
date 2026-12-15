import os
from pathlib import Path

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
    "user", ["dub19", "", "../x", "other/image", "User", "bad:id", "test\n"]
)
def test_never_accept_owner_or_redirect(monkeypatch, user):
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
            assert login == {"identifier": "fixture", "secret": "dummy"}
            return {"access_token": "example"}
        assert bearer == "example"
        owner, _, name = path.split("/")[-3:]
        calls.append((owner, name))
        return {
            "name": name,
            "namespace": owner,
            "is_private": owner == "fixture",
            "permissions": {"read": True, "write": True, "admin": owner == "fixture"},
            **changes,
        }

    monkeypatch.setattr(p, "hub", request)
    return calls


@pytest.mark.parametrize(
    "change",
    [
        {"is_private": False},
        {"name": "not-scratch"},
        {"namespace": "dub19"},
        {"permissions": {"read": True, "write": False}},
    ],
)
def test_private_required_before_login(monkeypatch, change):
    mock_hub(monkeypatch, **change)
    monkeypatch.setattr(
        p.subprocess, "run", lambda *a, **k: pytest.fail("unexpected write")
    )
    with pytest.raises(ValueError):
        p.probe("private", "fixture", "dummy")


def test_only_scratch(monkeypatch, capsys):
    calls = mock_hub(monkeypatch)
    seen = []

    def login(cmd, **kwargs):
        assert cmd[1] == "login" and "dummy" not in cmd
        assert kwargs["input"] == b"dummy" and kwargs["capture_output"]
        assert set(kwargs["env"]) == {"PATH", "HOME"}

    def copy(root, ref, auth):
        assert ref.startswith("fixture/aio-fleet-rehearsal:probe-")
        assert auth.parent == root
        seen.append(root)
        return "sha256:example"

    monkeypatch.setattr(p.subprocess, "run", login)
    monkeypatch.setattr(p, "copy_check", copy)
    p.probe("private", "fixture", "dummy")
    assert len(seen) == 1 and not seen[0].exists()
    assert calls == [("fixture", p.SCRATCH)] * 3
    output = capsys.readouterr().out
    assert "dummy" not in output and "fixture" not in output


@pytest.mark.parametrize("admin", [True, False])
def test_grants_never_write(monkeypatch, admin):
    calls = mock_hub(
        monkeypatch, permissions={"read": True, "write": True, "admin": admin}
    )
    monkeypatch.setattr(
        p.subprocess, "run", lambda *a, **k: pytest.fail("unexpected command")
    )
    if admin:
        with pytest.raises(ValueError):
            p.probe("grants", "fixture", "dummy")
    else:
        p.probe("grants", "fixture", "dummy")
        assert calls == [
            ("dub19", repo)
            for repo in ("aio-base", "fastcrw-aio", "gbrain-aio", "honcho-aio")
        ]


@pytest.mark.parametrize(
    "ref",
    [
        "dub19/aio-fleet-rehearsal:probe-" + "a" * 32,
        "test/fastcrw-aio:probe-" + "a" * 32,
        "test/aio-fleet-rehearsal:latest",
    ],
)
def test_no_other_destination(tmp_path, ref):
    for local in [False, True]:
        with pytest.raises(ValueError):
            p.copy_check(tmp_path, ref, tmp_path / "auth", loopback=local)


if os.getenv("AIO_LOOPBACK_REGISTRIES") == "1":

    def test_copy_real_manifest(tmp_path):
        auth = tmp_path / "auth.json"
        auth.write_text('{"auths":{}}')
        digest = p.copy_check(
            tmp_path, "127.0.0.1:5111/factory/identity:trial", auth, loopback=True
        )
        assert digest == "sha256:" + p.sha(
            (tmp_path / "download" / "manifest.json").read_bytes()
        )
