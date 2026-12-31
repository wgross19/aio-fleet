import json
from copy import deepcopy
from datetime import UTC, datetime

import pytest
from test_public_release import complete

from aio_fleet import release_feed as rf
from aio_fleet.promotion import Hold

NOW = 1800000000
MERGED = datetime.fromtimestamp(NOW - 10, UTC).isoformat()


def sample():
    repo, _ = complete("fastcrw-aio")
    xml = repo.name + ".xml"
    icon = "icons/fastcrw-aio.png"
    row = {k: k for k in rf.FIELDS}
    row.update(
        Name=repo.name,
        Repository="dub19/fastcrw-aio:latest",
        TemplateURL="https://" + rf.RAW + rf.PREFIX + xml,
        Icon="https://" + rf.RAW + rf.PREFIX + icon,
        Privileged="false",
        Network="bridge",
    )
    fields = "".join(f"<{k}>{v}</{k}>" for k, v in row.items())
    text = (
        "<Container>"
        + fields
        + "<Changes>Release notes</Changes><Category>Tools:Utilities AI</Category>"
        + '<Config Type="Port" Target="3000" Mode="tcp">3000</Config></Container>'
    )
    row.update(
        Repository="dub19/" + repo.name,
        CategoryList=["AI", "Tools-Utilities"],
        ChangeLogPresent="1",
        Config=[
            {
                "@attributes": {"Type": "Port", "Target": "3000", "Mode": "tcp"},
                "value": "3000",
            }
        ],
    )
    assets = {xml: text.encode(), icon: b"\x89PNG\r\n\x1a\nimage"}
    data = {"applist": [row], "last_updated_timestamp": NOW - 5}
    return repo, assets, data


@pytest.mark.parametrize(
    "fault",
    [
        "",
        "mirror",
        "old",
        "future",
        "stale",
        "entry",
        "duplicate",
        "missing",
        "config",
        "value",
        "mode",
        "category",
        "path",
        "icon",
        "privileged",
        "blacklist",
        "deprecated",
        "link",
        "notes",
        "repository",
        "changes",
        "malformed",
    ],
)
def test_only_fresh_primary_and_exact_files(fault):
    repo, assets, data = sample()
    row = data["applist"][0]
    if fault == "old":
        data["last_updated_timestamp"] = NOW - 11
    elif fault == "future":
        data["last_updated_timestamp"] = NOW + 301
    elif fault == "stale":
        data["last_updated_timestamp"] = NOW - 86410
    elif fault == "entry":
        data["applist"] = {}
    elif fault == "duplicate":
        data["applist"].append(deepcopy(row))
    elif fault == "missing":
        row.pop("Project")
    elif fault == "config":
        row["Config"].clear()
    elif fault == "mode":
        row["Config"][0]["@attributes"]["Mode"] = "udp"
    elif fault == "value":
        row["Config"][0]["value"] = "4444"
    elif fault == "category":
        row["CategoryList"].pop()
    elif fault in ("privileged", "blacklist", "deprecated"):
        row[fault.title()] = "true"
    elif fault == "link":
        row["TemplateURL"] = "https://example.org/untrusted.xml"
    elif fault == "notes":
        row["ChangeLogPresent"] = "0"
    elif fault == "repository":
        row["Repository"] = "somebody/other:latest"
    elif fault == "changes":
        row["Changes"] = "Previous release"
    elif fault == "malformed":
        row["Support"] = []

    def get(host, path, limit):
        if host == rf.HOST:
            assert path == rf.PATH
            if fault == "mirror":
                raise Hold("no primary")
            return json.dumps(data).encode()
        assert host == rf.RAW and path.startswith(rf.PREFIX)
        if (
            fault == "path"
            and path.endswith(".xml")
            or fault == "icon"
            and path.endswith(".png")
        ):
            return b"different"
        return assets[path.removeprefix(rf.PREFIX)]

    def exercise():
        return rf.verify(repo, assets, MERGED, get=get, now=lambda: NOW)

    if fault:
        with pytest.raises(Hold):
            exercise()
    else:
        report = exercise()
        assert report["settings"] == 1 and report["changes"] == "linked-template"
        row["Changes"] = "Release notes"
        data["applist"] = {"app": row}
        assert exercise()["changes"] == "feed-and-template"


def test_old_scan_never_passes_even_for_old_merges():
    repo, assets, data = sample()
    data["last_updated_timestamp"] = NOW - 86401
    with pytest.raises(Hold, match="fresh"):
        rf.compare(repo, assets, data, "2020-12-01T12:00:00Z", NOW)


@pytest.mark.parametrize(
    "stamp", [NOW - 11, NOW - 86401, NOW + 301, True, NOW - 0.5, ""]
)
def test_only_recent_premerge_scans_are_routine_waits(stamp):
    repo, assets, data = sample()
    data["last_updated_timestamp"] = stamp
    with pytest.raises(Hold) as err:
        rf.compare(repo, assets, data, MERGED, NOW)
    assert isinstance(err.value, rf.PendingScan) == (stamp == NOW - 11)
