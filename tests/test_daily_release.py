from datetime import date, datetime

import pytest

from aio_fleet.daily_release import select_daily


def release(tag, ts, **overrides):
    return dict(
        dict(tag_name=tag, published_at=ts, prerelease=False, draft=False), **overrides
    )


def select(*items, now="2026-12-07T05:37:00Z", **options):
    return select_daily(
        app="fastcrw-aio",
        now=datetime.fromisoformat(now),
        releases=list(items),
        current="v0.53.0",
        **options,
    )


EARLY = release("v0.53.1", "2026-12-06T11:01:07Z")
MIDDLE = release("v0.54.0", "2026-12-06T13:56:17Z")
FINAL = release("v0.54.1", "2026-12-07T02:01:02Z")


def test_crw_example_unsorted_and_delayed():
    result = select(MIDDLE, FINAL, EARLY, now="2026-12-07T09:43:00Z")
    assert result.tag == "v0.54.1"
    assert result.slot == "fastcrw-aio/stable/2026-12-07"


def test_new_day_does_not_replace_frozen_candidate():
    assert (
        select(
            release("v0.54.2", "2026-12-07T05:00:00Z"),
            release("v0.54.1", "2026-12-07T04:59:59Z"),
        ).tag
        == "v0.54.1"
    )


@pytest.mark.parametrize(
    "extra",
    [
        release("v0.54.2", "2026-12-06T17:00Z", draft=True),
        release("v0.60.847.0", "2026-12-06T17:00Z", prerelease=True),
        release("v0.54.2-rc.1", "2026-12-06T17:00Z"),
        release("v0.53.9", "2026-12-07T04:59Z"),
    ],
)
def test_previews_and_backports_do_not_displace_stable(extra):
    assert select(FINAL, extra).tag == FINAL["tag_name"]


def test_quiet_day_and_old_version():
    assert select() is None
    assert select(release("v0.53.0", "2026-12-06T16:00Z")) is None


def test_claimed_slot_no_second_candidate():
    assert select(FINAL, claimed=True) is None


def test_catch_up_missed_days_in_one_decision():
    assert select(EARLY, FINAL, now="2026-12-08T06:00Z") is None
    assert (
        select(EARLY, FINAL, now="2026-12-08T06:00Z", last_closed=date(2026, 12, 5)).tag
        == "v0.54.1"
    )


@pytest.mark.parametrize(
    "now,first,last,end",
    [
        (
            "2026-03-09T04:37Z",
            "2026-03-08T05:00Z",
            "2026-03-09T03:59Z",
            "2026-03-09T04:00Z",
        ),
        (
            "2026-11-02T05:37Z",
            "2026-11-01T04:00Z",
            "2026-11-02T04:59Z",
            "2026-11-02T05:00Z",
        ),
    ],
)
def test_local_calendar_includes_short_and_long_days(now, first, last, end):
    assert select(release("v0.54.0", first), now=now)
    assert select(release("v0.54.0", last), now=now)
    assert select(release("v0.54.0", end), now=now) is None


def test_ambiguous_metadata():
    with pytest.raises(ValueError):
        select(release("v0.54.0", "2026-12-06T10:00"))
    with pytest.raises(ValueError):
        select(dict(FINAL, prerelease=None))


def test_earliest_start_and_cumulative_changes():
    assert select(FINAL, now="2026-12-07T05:36:59Z") is None
    result = select(FINAL, EARLY, MIDDLE, FINAL)
    assert result.included_tags == ("v0.53.1", "v0.54.0", "v0.54.1")


def test_reject_ambiguous_selection():
    with pytest.raises(ValueError, match="conflicting"):
        select(FINAL, dict(FINAL, tag_name="0.54.1"))
    with pytest.raises(ValueError, match="publication"):
        select(dict(FINAL, published_at=None))
    with pytest.raises(ValueError, match="watermark"):
        select(FINAL, last_closed=date(2026, 12, 7))


def test_history_reads_past_page_one(monkeypatch):
    from aio_fleet import daily_release

    pages = iter([[EARLY] * 100, [FINAL]])
    monkeypatch.setattr(daily_release, "http_json", lambda url: next(pages))
    assert select(*daily_release.release_history("fastcrw/crw")).tag == "v0.54.1"


def test_offline_preview(monkeypatch, tmp_path, capsys):
    import json
    import sys

    from aio_fleet import daily_release

    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps([EARLY, FINAL]))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "plan",
            "--app",
            "fastcrw-aio",
            "--current",
            "v0.53.0",
            "--now",
            "2026-12-07T05:37Z",
            "--snapshot",
            str(path),
        ],
    )
    daily_release.main()
    report = json.loads(capsys.readouterr().out)
    assert report["mode"] == "preview"
    assert report["upstream"] == "fastcrw/crw"
    assert report["candidate"]["tag"] == "v0.54.1"
