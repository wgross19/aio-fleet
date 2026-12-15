"""Exercise the actual composite guard with a local Git remote, without publishing."""

import os
import subprocess
from pathlib import Path

import pytest
import yaml


@pytest.mark.parametrize(
    "case", ["current", "stale", "wrong_checkout", "unavailable", "short"]
)
def test_publish_freshness(tmp_path, case):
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
    git("remote", "add", "origin", "missing" if case == "unavailable" else ".")
    if case in {"wrong_checkout", "stale"}:
        git("checkout", "-q", "--detach", old)
    target = old if case == "stale" else current
    if case == "short":
        target = target[:12]
    action = (
        Path(__file__).parents[1] / ".github/actions/publish-registry-images/action.yml"
    )
    body = yaml.safe_load(action.read_text())["runs"]["steps"][0]["run"]
    guard, boundary, _ = body.partition("args=(")
    assert boundary
    result = subprocess.run(
        ["bash", "-c", guard],
        cwd=tmp_path,
        env={**os.environ, "TARGET_SHA": target, "TARGET_REPO_PATH": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert (result.returncode == 0) == (case == "current"), result.stderr
