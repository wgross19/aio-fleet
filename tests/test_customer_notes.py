from datetime import date
import pytest
from aio_fleet.customer_notes import changes, markdown


def make(tag, body, day=10):
    return dict(
        tag_name=tag,
        body=body,
        draft=False,
        prerelease=False,
        published_at=f"2026-12-{day}T14:00:00Z",
    )


def plan(body):
    history = changes(
        [
            make("v1.1.0", body),
            make("v1.2.0", "new", 14),
            make("v1.1.4", "future", 15),
            make("v1.0.0", "old"),
        ],
        "v1.0.0",
        "v1.2.0",
        date(2026, 12, 15),
    )
    return dict(
        app="honcho-aio",
        upstream="plastic-labs/honcho",
        previous=["v1.0.0-aio.1"],
        candidate=dict(history=history, tag="v1.2.0", upstream_sha="b" * 40),
    )


def test_missed_version_impact_survives_daily_window():
    result = markdown(plan("BREAKING database migrations @someone [attack](bad)"))
    assert "v1.1.0" in result and "v1.2.0" in result
    assert "migration" in result and "breaking changes" in result
    assert (
        "v1.1.4" not in result and "@someone" not in result and "attack" not in result
    )


@pytest.mark.parametrize("missing", [None, "", " <html>error</html>"])
def test_reject_incomplete_history(missing):
    with pytest.raises(ValueError, match="Missing"):
        markdown(plan(missing))


def test_history_rewrite_with_inline_head_is_markdown():
    result = markdown(
        plan(
            "### Fixed\n- A clean sync now clears an open `<head>` history rewrite failure."
        )
    )
    assert "v1.1.0" in result
    assert "<head>" not in result


@pytest.mark.parametrize(
    "page", ["\ufeff  <!DOCTYPE html>", " \n<HEAD>", "<html lang='en'>"]
)
def test_real_html_pages_with_leading_whitespace_are_rejected(page):
    with pytest.raises(ValueError, match="Missing"):
        markdown(plan(page))


def test_fastcrw_warns_before_replacement_and_keeps_upstream_text_out():
    draft = plan("migration @someone [upgrade](https://example.invalid)")
    draft.update(app="fastcrw-aio", upstream="fastcrw/crw")
    result = markdown(draft)
    before = result.split("### Before updating\n\n")[1].split("\n\n### Upstream")[0]
    first = before.splitlines()[0]
    assert first.startswith("- **Pause automatic updates.")
    assert (
        "https://github.com/wgross19/fastcrw-aio/blob/main/docs/upgrading.md" in first
    )
    assert "stop the container" in first and "/config and /data" in first
    assert "anonymous volumes" in first and "both path mappings" in first
    assert "custom engine lists" in before and "Test your settings on a copy" in before
    assert "ports and credentials" in before and "restore the matching" in before
    assert "@someone" not in result and "example.invalid" not in result


@pytest.mark.parametrize("app", ["honcho-aio", "gbrain-aio"])
def test_other_apps_keep_their_upgrade_instructions(app):
    draft = plan("migration")
    draft["app"] = app
    result = markdown(draft)
    before = result.split("### Before updating\n\n")[1].split("\n\n### Upstream")[0]
    assert before.startswith("- Save your Unraid template")
    assert "Keep your current paths, ports and credentials." in before
    assert "fastcrw-aio" not in result and "custom engine lists" not in result
