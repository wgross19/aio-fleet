import base64
import json
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
from defusedxml.ElementTree import fromstring
from test_source_preview import case

from aio_fleet import release_chain as rc
from aio_fleet import release_listing
from aio_fleet import source_evidence as se
from aio_fleet.manifest import DUAL

BASE, FIRST, INTERMEDIATE, SECOND, MAIN, OTHER = [c * 40 for c in "123456"]
PR_TREES = {FIRST: "9" * 40, SECOND: "a" * 40}
BOT = {"login": "aio-fleet[bot]", "id": se.BOT, "type": "Bot"}


def sample(app="fastcrw-aio"):
    repo, entry, docker = case(app)
    plan = entry["plan"]
    plan.update(window_start="2026-12-12", previous=["v1.2.2-aio.3", "v1.2.1-aio.1"])
    plan["candidate"]["history"] = [
        {"tag": "v1.2.3", "notes_sha256": "a" * 64, "signals": ["auth", "port"]}
    ]
    entry.update(id=rc.transaction(plan), closed="2026-12-14")
    return repo, entry, docker


def template(repo):
    baseline = repo.raw["saved_template"]
    fields = []
    for value in baseline["ports"]:
        name, mode = value.split(":")
        fields.append(
            f'<Config Name="service" Target="{name}" Mode="{mode}" Type="Port" Description="Map this service"/>'
        )
    for name in baseline["variables"]:
        fields.append(
            f'<Config Name="input" Target="{name}" Type="Variable" Mask="true" Description="Set this input"/>'
        )
    return (
        f'<Container version="2"><Repository>{repo.image_name}</Repository>'
        f"<Changes>old</Changes>{''.join(fields)}</Container>"
    ).encode()


def first_gbrain_cutover():
    repo, entry, _ = sample("gbrain-aio")
    plan = entry["plan"]
    plan["previous"] = ["v0.60.764.0-aio.1", "v0.60.607.0-aio.1"]
    entry["id"] = rc.transaction(plan)
    return repo, entry


def test_gbrain_precautions_reach_all_public_surfaces():
    repo, entry = first_gbrain_cutover()
    paths = []
    for value in repo.raw["saved_template"]["paths"]:
        path, mode = value.split(":")
        paths.append(
            f'<Config Name="folder" Target="{path}" Mode="{mode}" Type="Path" Description="Map this directory"/>'
        )
    original = {
        "README.md": b"# gbrain-aio\n\nNotes\n",
        "CHANGELOG.md": b"# Changelog\n\n## v0.60.764.0-aio.1 - 2026-11-23\n",
        "gbrain-aio.xml": template(repo).replace(
            b"</Container>", "".join(paths).encode() + b"</Container>"
        ),
    }
    changes = rc.metadata(repo, entry, original)
    listing = release_listing.expected(
        repo, entry, {"version": "v1.2.3-aio.1", "main_sha": MAIN}
    )
    warning = rc.upgrade_warning(repo, entry)
    for surface in (
        changes["README.md"].decode(),
        changes["CHANGELOG.md"].decode(),
        fromstring(changes["gbrain-aio.xml"]).findtext("Changes"),
        listing["body"],
    ):
        assert surface.replace("\r\n", "\n").count(warning.strip()) == 1
    assert listing["body"].startswith(warning)
    pin = "sha-17b447a07dae69a60b79d58376404eccccb03086"
    for phrase in (
        "Before clicking Update",
        "AMD64 only",
        "ARM64",
        "dub19/gbrain-aio:" + pin,
        "ghcr.io/wgross19/gbrain-aio:" + pin,
        "cannot serve HTTPS",
        "requires assisted preparation",
        "separate cold copy",
        "PostgreSQL ownership offline",
        "Never change ownership in place",
        "writer reservation",
        "document share",
        "embedding model",
        "docs/upgrading.md",
    ):
        assert phrase in warning


@pytest.mark.parametrize(
    "fault", ["missing", "newest_release", "source_tag", "platforms", "index"]
)
def test_gbrain_recovery_pin_drift_requires_review(monkeypatch, fault):
    repo, entry = first_gbrain_cutover()
    doc = json.loads(rc.reviewed_text("docs/legacy-channels.json"))
    if fault == "missing":
        del doc[repo.name]
    else:
        doc[repo.name][fault] = "changed"
    monkeypatch.setattr(rc, "reviewed_text", lambda _: json.dumps(doc))
    with pytest.raises(ValueError, match="recovery pin"):
        rc.notes(repo, entry)


def test_gbrain_pin_applies_only_to_first_amd64_cutover():
    repo, entry = first_gbrain_cutover()
    dual = replace(repo, raw={**repo.raw, "publish_platforms": DUAL})
    assert "ARM64" not in rc.notes(dual, entry)
    repo, later, _ = sample("gbrain-aio")
    assert "AMD64 only" in rc.notes(repo, later)
    assert "sha-17b" not in rc.notes(repo, later)
    assert "assisted preparation" not in rc.notes(repo, later)
    for app in ("honcho-aio", "fastcrw-aio"):
        repo, other, _ = sample(app)
        assert (
            rc.notes(repo, other)
            == rc.markdown(other["plan"]).replace("## ", "### ", 1).strip()
        )


def setup():
    repo, entry, docker = sample()
    xml = repo.name + ".xml"
    root = rc.github(repo.github_repo)
    objects = {}

    def read(url):
        return deepcopy(objects[url])

    def add_blob(value):
        key = rc.blob_id(value)
        for path in (root, rc.github(rc.CATALOG)):
            objects[path + "/git/blobs/" + key] = {
                "sha": key,
                "size": len(value),
                "encoding": "base64",
                "content": base64.b64encode(value).decode(),
            }
        return ("100644", "blob", key)

    def add_tree(ref, files, catalog=False):
        path = rc.github(rc.CATALOG) if catalog else root
        objects[path + "/git/trees/" + ref] = {
            "sha": ref,
            "truncated": False,
            "tree": [
                {"path": k, "mode": v[0], "type": v[1], "sha": v[2]}
                for k, v in files.items()
            ],
        }

    def add_main(path, ref):
        objects[path + "/git/ref/heads/main"] = {
            "object": {"sha": ref, "type": "commit"}
        }

    add_main(root, MAIN)
    add_main(rc.github(rc.CATALOG), OTHER)
    icon = add_blob(b"\x89PNG\r\n\x1a\nicon")
    add_tree("7" * 40, {"app-icon.png": icon})
    add_tree("8" * 40, {"fastcrw-aio.png": icon}, True)
    add_tree(
        OTHER, {"icons": ("040000", "tree", "8" * 40), xml: add_blob(b"old")}, True
    )
    files = {
        "README.md": add_blob(b"# fastcrw-aio\n\nInstall help\n"),
        "CHANGELOG.md": add_blob(
            b"# Changelog\n\n## v1.2.2-aio.3 - 2026-12-09\n\n- Prior release.\n"
        ),
        "Dockerfile": add_blob(docker),
        xml: add_blob(template(repo)),
        "assets": ("040000", "tree", "7" * 40),
    }
    add_tree(BASE, files)
    for number, phase, base, pr, merge in [
        (1, "source", BASE, FIRST, INTERMEDIATE),
        (2, "release", INTERMEDIATE, SECOND, MAIN),
    ]:
        edits = rc.generate(repo, entry, base, phase, read)
        files.update({k: add_blob(v) for k, v in edits.items()})
        # A lookup by commit can echo that commit ID even though the entries
        # are from its tree. The PR and squash share only the tree ID.
        add_tree(pr, files)
        add_tree(merge, files)
        add_tree(PR_TREES[pr], files)
        name = {"full_name": repo.github_repo}
        objects[f"{root}/pulls/{number}"] = {
            "state": "closed",
            "draft": False,
            "user": deepcopy(BOT),
            "number": number,
            "merged": True,
            "commits": 1,
            "changed_files": len(edits),
            "merge_commit_sha": merge,
            "base": {"sha": base, "ref": "main", "repo": name.copy()},
            "head": {"sha": pr, "repo": name.copy()},
        }
        for sha, event in [(pr, "pull_request"), (merge, "push")]:
            objects[root + "/commits/" + sha] = {
                "sha": sha,
                "author": deepcopy(BOT),
                "committer": {"id": 19864447, "login": "web-flow"},
                "commit": {
                    "verification": {"verified": True, "reason": "valid"},
                    "tree": {"sha": PR_TREES[pr]},
                },
                "parents": [{"sha": base}],
            }
            check = {
                "app": {"id": se.ISSUER},
                "id": int(sha[0]),
                "head_sha": sha,
                "status": "completed",
                "conclusion": "success",
                "name": se.CHECK_NAME,
                "external_id": se.check_external_id(repo, sha=sha, event=event),
            }
            objects[root + f"/commits/{sha}/check-runs?filter=latest&per_page=100"] = {
                "total_count": 1,
                "check_runs": [check],
            }
    return SimpleNamespace(
        repo=repo,
        entry=entry,
        read=read,
        objects=objects,
        root=root,
        collect=lambda: rc.collect(repo, entry, BASE, 1, 2, read),
    )


def test_two_signed_changes_and_cumulative_preview():
    c = setup()
    actual = c.collect()
    assert actual["source_pr"]["merged_sha"] == INTERMEDIATE
    assert actual["release_pr"]["merged_sha"] == MAIN
    assert actual["source_pr"]["merged_tree"] == PR_TREES[FIRST]
    assert actual["release_pr"]["merged_tree"] == PR_TREES[SECOND]
    assert rc.decide(c.repo, actual).action == "build_candidate"
    edits = rc.generate(c.repo, c.entry, INTERMEDIATE, "release", c.read)
    assert b"Prior release." in edits["CHANGELOG.md"]
    assert b"Verify existing credentials" in edits["fastcrw-aio.xml"]
    assert b"Install help" in edits["README.md"]
    assert b"v1.2.3-aio.1" in edits["README.md"]
    assert "icons/fastcrw-aio.png" in actual["catalog_assets"]
    with pytest.raises(ValueError, match="Main moved"):
        first = rc.proposal(c.repo, c.entry, BASE, "source", 1, c.read, merged=True)
        se.verify_merge(c.repo, first, c.read)
    c.objects[c.root + "/git/ref/heads/main"]["object"]["sha"] = BASE
    assert rc.preview(c.repo, c.entry, c.read)["cumulative_releases"] == 1
    c.objects[c.root + "/pulls/1"].update(state="open", merged=False)
    assert rc.proposal(c.repo, c.entry, BASE, "source", 1, c.read)["sha"] == FIRST


@pytest.mark.parametrize("path", ["README.md", "fastcrw-aio.xml"])
def test_preview_rejects_partial_reversal_before_reservation(path):
    c = setup()
    c.objects[c.root + "/git/ref/heads/main"]["object"]["sha"] = BASE
    original = c.objects[c.root + "/git/trees/" + BASE]["tree"]
    released = c.objects[c.root + "/git/trees/" + MAIN]["tree"]
    row = next(item for item in original if item["path"] == path)
    previous = row["sha"]
    row["sha"] = next(item["sha"] for item in released if item["path"] == path)
    assert row["sha"] != previous
    with pytest.raises(ValueError, match="Expected release edit missing"):
        rc.preview(c.repo, c.entry, c.read)
    row["sha"] = previous
    assert set(rc.preview(c.repo, c.entry, c.read)["files"]) == {
        "Dockerfile",
        "CHANGELOG.md",
        "README.md",
        "fastcrw-aio.xml",
    }


@pytest.mark.parametrize("which", [1, 2])
@pytest.mark.parametrize(
    "fault",
    [
        "unsigned",
        "signer",
        "alternate",
        "bot",
        "parent",
        "merge-parent",
        "merge-tree",
        "wrong-tree-id",
        "merge-signature",
        "merge-issuer",
        "pr-issuer",
        "skip",
        "diff",
        "base",
        "head",
        "fork",
        "mode",
        "extra",
        "truncated",
        "duplicate",
        "wrong-blob",
        "unmerged",
        "replay",
        "tip",
    ],
)
def test_fail_closed(which, fault):
    c = setup()
    head, merged = (FIRST, INTERMEDIATE) if which == 1 else (SECOND, MAIN)
    pr = c.objects[c.root + "/pulls/" + str(which)]
    original = c.objects[c.root + "/commits/" + head]
    result = c.objects[c.root + "/commits/" + merged]
    tree = c.objects[c.root + "/git/trees/" + PR_TREES[head]]

    def check(ref):
        return c.objects[
            c.root + f"/commits/{ref}/check-runs?filter=latest&per_page=100"
        ]["check_runs"][0]

    if fault == "unsigned":
        original["commit"]["verification"]["verified"] = False
    elif fault == "signer":
        original["committer"]["id"] = 999
    elif fault == "alternate":
        original["author"]["login"] = "other[bot]"
    elif fault == "bot":
        pr["user"]["id"] = 99
    elif fault == "parent":
        original["parents"].append({"sha": OTHER})
    elif fault == "merge-parent":
        result["parents"][0]["sha"] = OTHER
    elif fault == "merge-tree":
        result["commit"]["tree"]["sha"] = OTHER
    elif fault == "wrong-tree-id":
        tree["sha"] = head
    elif fault == "merge-signature":
        result["commit"]["verification"]["reason"] = "invalid"
    elif fault == "merge-issuer":
        check(merged)["app"]["id"] = 19864447
    elif fault == "pr-issuer":
        check(head)["app"]["id"] = 19864447
    elif fault == "skip":
        check(merged)["conclusion"] = "skipped"
    elif fault == "diff":
        tree["tree"][-1]["sha"] = OTHER
    elif fault == "base":
        pr["base"]["sha"] = OTHER
    elif fault == "head":
        pr["head"]["sha"] = "bad"
    elif fault == "fork":
        pr["head"]["repo"]["full_name"] = "someone/fork"
    elif fault == "mode":
        tree["tree"][0]["mode"] = "120000"
    elif fault == "extra":
        tree["tree"].append(
            {"path": "other", "mode": "100644", "sha": OTHER, "type": "blob"}
        )
    elif fault == "truncated":
        tree["truncated"] = True
    elif fault == "duplicate":
        tree["tree"].append(tree["tree"][0])
    elif fault == "wrong-blob":
        ref = next(
            x["sha"]
            for x in c.objects[c.root + "/git/trees/" + BASE]["tree"]
            if x["path"] == "Dockerfile"
        )
        c.objects[c.root + "/git/blobs/" + ref].update(size=1, content="YQ==")
    elif fault == "unmerged":
        pr["merged"] = False
    elif fault == "replay":
        check(head)["id"] = check(merged)["id"]
    elif fault == "tip":
        c.objects[c.root + "/git/ref/heads/main"]["object"]["sha"] = OTHER
    with pytest.raises(ValueError):
        c.collect()


@pytest.mark.parametrize(
    "change", ["log", "readme", "changes", "mask", "empty", "dtd", "already"]
)
def test_generated_files_reject_unsafe_input(change):
    c = setup()
    name = "fastcrw-aio.xml"
    values = {
        "README.md": b"# fastcrw-aio\n",
        "CHANGELOG.md": b"# Changelog\n\n## v1.2.2-aio.3 - 2026-12-09\n",
        name: template(c.repo),
    }
    if change == "log":
        values["CHANGELOG.md"] = b"# Changelog\n"
    elif change == "readme":
        values["README.md"] += rc.START.encode()
    elif change == "changes":
        values[name] += b"<Changes>second</Changes>"
    elif change == "mask":
        values[name] = values[name].replace(b'Mask="true"', b'Mask="false"')
    elif change == "empty":
        values[name] = b"<Container><Changes>old</Changes></Container>"
    elif change == "dtd":
        values[name] = b"<!DOCTYPE Container>" + values[name]
    elif change == "already":
        values["CHANGELOG.md"] += b"v1.2.3-aio.1"
    with pytest.raises(ValueError):
        rc.metadata(c.repo, c.entry, values)


@pytest.mark.parametrize("app", rc.APPS)
def test_retry_rechecks_original_closed_window(monkeypatch, app):
    repo, entry, _ = sample(app)
    plan = deepcopy(entry["plan"])
    del plan["window_start"], plan["window_end"]
    plan["candidate"].pop("tarball_sha256")
    if app != "fastcrw-aio":
        entry["plan"]["candidate"].pop("tarball_sha256")
        entry["id"] = rc.transaction(entry["plan"])

    def discover(app, now, prior):
        assert (
            app == repo
            and now.date().isoformat() == "2026-12-15"
            and str(prior) == "2026-12-11"
        )
        return deepcopy(plan)

    monkeypatch.setattr(rc, "discover", discover)
    monkeypatch.setattr(rc, "resolve_github_tarball_sha", lambda *_: "b" * 64)
    rc.refresh(repo, entry)
    plan["candidate"]["history"][0]["notes_sha256"] = "1" * 64
    with pytest.raises(ValueError, match="Frozen"):
        rc.refresh(repo, entry)
