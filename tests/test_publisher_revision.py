"""Exercise the publisher revision check entirely against local Git objects."""

import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[1]
CHECK = ".github/scripts/require-current-publisher.sh"


def test_protected_callers_check_fleet_before_login_and_copy():
    jobs = yaml.safe_load((ROOT / ".github/workflows/control-plane.yml").read_text())[
        "jobs"
    ]
    for key in ("manual-registry-publish", "poll-registry-publish"):
        job = jobs[key]
        assert "github.repository == 'wgross19/aio-fleet'" in job["if"]
        assert "github.ref == 'refs/heads/main'" in job["if"]
        steps = job["steps"]
        names = [s["name"] for s in steps]
        for i in (
            1,
            names.index("Prepare Docker auth config") - 1,
            names.index("Publish registry images") - 1,
        ):
            assert steps[i] == {"name": names[i], "run": "bash " + CHECK}
        assert (
            names.index("Prepare Docker auth config")
            < names.index("Log in to Docker Hub")
            < names.index("Log in to GHCR")
        )


@pytest.mark.parametrize(
    "case",
    [
        "dispatch",
        "poll",
        "probe",
        "stale",
        "mismatch",
        "short",
        "unavailable",
        "fork",
        "topic",
        "other",
        "self-hosted",
        "scheduled-probe",
    ],
)
def test_current_publisher(tmp_path, case):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q", "-b", "main")
    for msg in ("first", "second"):
        git(
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.org",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            msg,
        )
    current, old = git("rev-parse", "HEAD"), git("rev-parse", "HEAD~")
    if case in ("stale", "mismatch"):
        git("checkout", "-q", "--detach", old)
    target = old if case == "stale" else current
    repo = "wgross19/aio-fleet"
    origin = "fork/aio-fleet" if case == "fork" else repo
    name = (
        "publisher-probe" if case in ("probe", "scheduled-probe") else "control-plane"
    )
    event = "schedule" if case in ("poll", "scheduled-probe") else "workflow_dispatch"
    remote = tmp_path / "missing" if case == "unavailable" else tmp_path
    result = subprocess.run(
        ["bash", str(ROOT / CHECK)],
        cwd=tmp_path,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "GIT_ALLOW_PROTOCOL": "file",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.{remote.as_uri()}.insteadOf",
            "GIT_CONFIG_VALUE_0": f"https://github.com/{repo}.git",
            "GITHUB_SHA": target[:10] if case == "short" else target,
            "GITHUB_EVENT_NAME": "pull_request" if case == "other" else event,
            "GITHUB_REF": "refs/heads/topic" if case == "topic" else "refs/heads/main",
            "GITHUB_WORKFLOW_REF": f"{origin}/.github/workflows/{name}.yml@refs/heads/main",
            "RUNNER_ENVIRONMENT": "self-hosted"
            if case == "self-hosted"
            else "github-hosted",
        },
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert (result.returncode == 0) == (case in ("dispatch", "poll", "probe")), (
        result.stderr
    )
