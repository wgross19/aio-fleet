from __future__ import annotations

import json
import os

import pytest


@pytest.fixture(autouse=True)
def _isolate_git_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)


@pytest.fixture
def publisher_routes(tmp_path, monkeypatch):
    """Exercise publishing rules independently of the live cutover schedule."""
    from aio_fleet import publisher_policy

    monkeypatch.setattr(
        publisher_policy, "__file__", str(tmp_path / "src/aio_fleet/publisher_policy.py")
    )

    def configure(route):
        channels = {app: {"route": route} for app in publisher_policy.APPS}
        (tmp_path / "production.json").write_text(
            json.dumps({"schema": 1, "channels": channels})
        )

    return configure
