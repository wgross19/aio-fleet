import pytest

from aio_fleet import fastcrw_probe as probe


def volumes():
    return [
        {"Destination": path, "Type": "volume", "Name": name}
        for path, name in [("/config", "first"), ("/data", "second")]
    ]


def test_distinct_volumes():
    probe.check_volumes(volumes())


@pytest.mark.parametrize(
    "change",
    [
        {"Name": "first"},
        {"Name": ""},
        {"Type": "bind"},
        {"Destination": "/config"},
        {"Destination": "/unrelated"},
    ],
)
def test_ambiguous_storage(change):
    mounts = volumes()
    mounts[1].update(change)
    with pytest.raises(RuntimeError):
        probe.check_volumes(mounts)


def test_incomplete_or_duplicated():
    for mounts in ([], volumes()[:1], volumes() * 2):
        with pytest.raises(RuntimeError):
            probe.check_volumes(mounts)


@pytest.mark.parametrize(
    "runner,host", [("self-hosted", ""), ("github-hosted", "tcp://other")]
)
def test_no_external_copy(monkeypatch, runner, host):
    monkeypatch.setenv("RUNNER_ENVIRONMENT", runner)
    monkeypatch.setenv("DOCKER_HOST", host)
    with pytest.raises(RuntimeError, match="hosted runner"):
        probe.restore_fixture("old", "candidate")
