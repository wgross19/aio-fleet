from types import SimpleNamespace

import pytest
from test_release_chain import BASE, setup

from aio_fleet import qualification_preview as preview


def test_only_verified_pair_is_exported(tmp_path):
    ctx = setup()
    ctx.objects[ctx.root + "/git/ref/heads/main"]["object"]["sha"] = BASE
    chain = preview.chain
    repo = ctx.repo
    expected = chain.preview(repo, ctx.entry, ctx.read)
    _, files = chain.tree(repo.github_repo, BASE, ctx.read)
    before = {
        k: chain.file_at(repo.github_repo, files, k, ctx.read)
        for k in expected["files"]
    }
    after = preview.proposals(repo, ctx.entry, before, expected)
    output = tmp_path / "new"
    preview.write(output, expected, before, after)
    assert b"v1.2.3" in (output / "source.patch").read_bytes()
    assert b"Dockerfile" not in (output / "release.patch").read_bytes()
    assert b"fastcrw-aio.xml" in (output / "release.patch").read_bytes()
    with pytest.raises(FileExistsError):
        preview.write(output, expected, before, after)
    expected["files"]["Dockerfile"] = "0" * 64
    with pytest.raises(preview.Hold):
        preview.proposals(repo, ctx.entry, before, expected)


@pytest.mark.parametrize("flag", ["writer", "active"])
def test_never_takes_over_existing_release(flag):
    with pytest.raises(preview.Hold, match="already exists"):
        preview.inspect(
            SimpleNamespace(repo=None, data={flag: {"id": "other"}}), {}, "v1", None
        )


@pytest.mark.parametrize("app", preview.APPS)
def test_no_classification_can_waive_required_release_checks(app):
    baseline = preview.coverage(app, [], ["docs/README.md"])
    assert "independent restore" in baseline["checks"]
    assert ("authenticated MCP" in baseline["checks"]) == (app == "gbrain-aio")
    for missing in [None, [], ["../docs/../README.md"], ["bad\npath"]]:
        full = preview.coverage(app, [], missing)
        assert full["checks"] == baseline["checks"]
        assert full["extended"] == sorted(preview.RISK)
    risk = preview.coverage(
        app,
        [{"signals": ["auth"]}],
        [
            "docs/migration.md",
            "src/storage/volume",
            "src/persistence/provider.ts",
            "bun.lock",
        ],
    )
    assert risk["checks"] == baseline["checks"]
    assert {
        "authentication",
        "migration",
        "storage",
        "embedding",
        "dependencies",
    } <= set(risk["extended"])
    assert preview.coverage(app, [{"signals": ["breaking"]}], ["README.md"])[
        "extended"
    ] == sorted(preview.RISK)


def test_reject_incomplete_upstream_pair(tmp_path):
    for pin in ("HEAD", "--quiet", BASE):
        with pytest.raises(preview.Hold):
            preview.paths_between(tmp_path, BASE, pin)


def test_review_all_new_or_unrecognized_changes():
    from aio_fleet import customer_notes

    assert set(preview.SIGNALS) == set(customer_notes.IMPACT)
    for item in ("src/new.ts", "auth/\ufffd", "provider\\alias"):
        r = preview.coverage("gbrain-aio", [{"signals": ["env"]}], [item, "volume"])
        assert "unknown" in r["review"]
        assert r["extended"] == sorted(preview.RISK)
    for signal, expects in preview.SIGNALS.items():
        review = preview.coverage("honcho-aio", [{"signals": [signal]}], ["runtime"])
        assert set(expects) <= set(review["review"])
