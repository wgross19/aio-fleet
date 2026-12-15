from argparse import Namespace
from pathlib import Path

import pytest
import yaml

from aio_fleet import cli
from aio_fleet.poll import PollTarget


def config():
    return Namespace(
        manifest="fleet.yml",
        unseen_prs_only=True,
        no_main=True,
        no_prs=False,
        create_checks=False,
        missing_checks_only=True,
        dry_run=False,
        format="json",
    )


def test_no_push_publication():
    workflow = yaml.load(
        Path(".github/workflows/control-plane.yml").read_text(), Loader=yaml.BaseLoader
    )
    assert workflow["on"]["push"]["branches"] == ["main"]
    jobs = workflow["jobs"]
    poll = next(s for s in jobs["control-plane"]["steps"] if s.get("id") == "poll")
    assert "--no-main --unseen-prs-only" in poll["run"]
    assert "github.event_name != 'push'" in jobs["poll-registry-publish"]["if"]
    assert (
        "github.event_name == 'workflow_dispatch'"
        in jobs["manual-registry-publish"]["if"]
    )


def test_no_publish_or_duplicate(monkeypatch, capsys):
    repo = cli.load_manifest(Path("fleet.yml")).repo("fastcrw-aio")
    targets = [PollTarget(repo, "a" * 40, "pull_request", "pr:1")]
    monkeypatch.setattr(cli, "poll_targets", lambda *a, **kw: targets)
    monkeypatch.setattr(
        cli, "existing_check_run", lambda *a, **kw: {"status": "in_progress"}
    )
    cli.cmd_poll(config())
    assert '"targets": []' in capsys.readouterr().out
    monkeypatch.setattr(cli, "existing_check_run", lambda *a, **kw: None)
    cli.cmd_poll(config())
    assert "a" * 40 in capsys.readouterr().out
    targets.append(PollTarget(repo, "b" * 40, "push", "main", publish=True))
    with pytest.raises(ValueError, match="non-PR"):
        cli.cmd_poll(config())
    args = config()
    args.no_main = False
    with pytest.raises(ValueError, match="PR-only"):
        cli.cmd_poll(args)
