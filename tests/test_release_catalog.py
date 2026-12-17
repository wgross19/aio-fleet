import base64
from copy import deepcopy

import pytest
from test_release_chain import BOT, OTHER, setup

from aio_fleet import release_api as api
from aio_fleet import release_catalog as cat
from aio_fleet.promotion import Hold

ROOT = cat.ROOT
KEY = "1" * 64
HEAD = "d" * 40
MERGE = "e" * 40
TREE = "b" * 40
VALIDATOR = b"name: Validate Catalog"
BRANCH = api.branch(cat.branch_key(KEY, OTHER), "catalog")


def mock_actions(objects, sha, event, branch, run):
    job = run + 10
    objects[ROOT + "/commits/" + sha + "/check-runs?filter=latest&per_page=100"] = {
        "total_count": 1,
        "check_runs": [
            {
                "name": "validate-catalog",
                "app": {"id": api.ACTIONS},
                "status": "completed",
                "head_sha": sha,
                "id": job,
                "conclusion": "success",
                "details_url": f"https://github.com/{cat.CATALOG}/actions/runs/{run}/job/{job}",
            }
        ],
    }
    path = ROOT + f"/actions/runs/{run}"
    repo = {"full_name": cat.CATALOG, "id": cat.CATALOG_ID}
    objects[path] = {
        "id": run,
        "workflow_id": cat.VALIDATOR_ID,
        "event": event,
        "head_sha": sha,
        "head_branch": branch,
        "path": cat.VALIDATOR,
        "run_attempt": 1,
        "status": "completed",
        "conclusion": "success",
        "repository": repo,
        "head_repository": repo.copy(),
    }
    objects[path + "/attempts/1/jobs?per_page=100"] = {
        "total_count": 1,
        "jobs": [
            {
                "id": job,
                "run_id": run,
                "run_attempt": 1,
                "head_sha": sha,
                "name": "validate-catalog",
                "runner_group_name": "GitHub Actions",
                "labels": ["ubuntu-latest"],
                "steps": [
                    {"name": n, "status": "completed", "conclusion": "success"}
                    for n in cat.STEPS
                ],
                "status": "completed",
                "conclusion": "success",
            }
        ],
    }


def catalog(monkeypatch, merged=False):
    f = setup()
    f.state = f.collect()
    changes = cat.edits(f.repo, f.state, OTHER, f.read)
    xml = f.repo.name + ".xml"
    assert list(changes) == [xml]
    doc = f.objects

    def blob(value):
        key = cat.blob_id(value)
        doc[ROOT + "/git/blobs/" + key] = {
            "sha": key,
            "size": len(value),
            "encoding": "base64",
            "content": base64.b64encode(value).decode(),
        }
        return key

    def entry(name, key, tree=False):
        return {
            "path": name,
            "mode": "040000" if tree else "100644",
            "type": "tree" if tree else "blob",
            "sha": key,
        }

    main = doc[ROOT + "/git/trees/" + OTHER]
    main["tree"].append(entry(".github", "a" * 40, True))
    monkeypatch.setattr(cat, "VALIDATOR_BLOB", blob(VALIDATOR))
    doc[ROOT + "/git/trees/" + "a" * 40] = {
        "sha": "a" * 40,
        "truncated": False,
        "tree": [entry("workflows", "c" * 40, True)],
    }
    doc[ROOT + "/git/trees/" + "c" * 40] = {
        "sha": "c" * 40,
        "truncated": False,
        "tree": [entry("validate-catalog.yml", cat.blob_id(VALIDATOR))],
    }
    head = deepcopy(main)
    head["sha"] = TREE
    for field in head["tree"]:
        if field["path"] == xml:
            field["sha"] = blob(changes[xml])
    doc[ROOT + "/git/trees/" + TREE] = head
    for sha in (HEAD, MERGE):
        doc[ROOT + "/git/trees/" + sha] = {**deepcopy(head), "sha": sha}
    doc[ROOT + "/rules/branches/main"] = [
        {"type": t, "ruleset_id": cat.RULE}
        for t in ("deletion", "non_fast_forward", "pull_request")
    ]
    doc[ROOT + "/rules/branches/main"].append(
        {
            "type": "required_status_checks",
            "ruleset_id": cat.RULE,
            "parameters": {
                "required_status_checks": [
                    {"context": "validate-catalog", "integration_id": api.ACTIONS}
                ]
            },
        }
    )
    doc[ROOT + "/git/ref/heads/main"]["object"]["sha"] = MERGE if merged else OTHER
    for sha in (HEAD, MERGE):
        doc[ROOT + "/commits/" + sha] = {
            "sha": sha,
            "author": deepcopy(BOT),
            "committer": {"login": "web-flow", "id": 19864447},
            "commit": {
                "verification": {"verified": True, "reason": "valid"},
                "tree": {"sha": TREE},
            },
            "parents": [{"sha": OTHER}],
        }
    doc[ROOT + "/pulls/3"] = {
        "number": 3,
        "state": "closed" if merged else "open",
        "commits": 1,
        "draft": False,
        "merged": merged,
        "user": deepcopy(BOT),
        "base": {"ref": "main", "sha": OTHER, "repo": {"full_name": cat.CATALOG}},
        "head": {"ref": BRANCH, "sha": HEAD, "repo": {"full_name": cat.CATALOG}},
        "changed_files": 1,
        "merge_commit_sha": MERGE,
        "merged_at": "2026-12-16T00:00:00Z",
    }
    mock_actions(doc, HEAD, "pull_request", BRANCH, 51)
    mock_actions(doc, MERGE, "push", "main", 52)
    return f


@pytest.mark.parametrize("merged", [False, True])
@pytest.mark.parametrize(
    "fault",
    [
        "",
        "bot",
        "files",
        "head",
        "source",
        "workflow",
        "approval",
        "branch",
        "unsigned",
        "icon",
        "tree",
        "wrong-tree-id",
        "actions",
        "app",
        "issuer",
        "required-step",
        "permissions",
        "settings",
        "event",
        "attempt",
        "job",
        "labels",
        "path",
    ],
)
def test_authorize_only_pinned_catalog(monkeypatch, merged, fault):
    f = catalog(monkeypatch, merged)
    doc = f.objects
    pr = doc[ROOT + "/pulls/3"]
    head = doc[ROOT + "/git/trees/" + TREE]
    run = doc[ROOT + "/actions/runs/51"]
    job = doc[ROOT + "/actions/runs/51/attempts/1/jobs?per_page=100"]["jobs"][0]
    checks = doc[ROOT + "/commits/" + HEAD + "/check-runs?filter=latest&per_page=100"]
    if fault == "bot":
        pr["user"]["id"] = 53
    if fault == "files":
        pr["changed_files"] = 2
    if fault == "head":
        pr["head"]["repo"]["full_name"] = "unknown/foreign"
    if fault == "source":
        f.state["catalog_assets"]["fastcrw-aio.xml"]["after"] = "1" * 40
    if fault == "workflow":
        monkeypatch.setattr(cat, "VALIDATOR_BLOB", "2" * 40)
    if fault == "approval":
        doc[ROOT + "/rules/branches/main"].pop()
    if fault == "branch":
        pr["head"]["ref"] = "other"
    if fault == "unsigned":
        doc[ROOT + "/commits/" + HEAD]["commit"]["verification"]["verified"] = False
    if fault == "icon":
        other = deepcopy(doc[ROOT + "/git/trees/" + "8" * 40])
        other["tree"][0]["sha"] = "1" * 40
        other["sha"] = "9" * 40
        doc[ROOT + "/git/trees/" + "9" * 40] = other
        next(r for r in head["tree"] if r["path"] == "icons")["sha"] = "9" * 40
    if fault == "tree":
        head["tree"].append(
            {"path": "extra", "mode": "100644", "type": "blob", "sha": "1" * 40}
        )
    if fault == "wrong-tree-id":
        head["sha"] = HEAD
    if fault == "actions":
        run["workflow_id"] = 53
    if fault == "app":
        checks["check_runs"][0]["app"]["id"] = api.ISSUER
    if fault == "issuer":
        checks["check_runs"][0]["details_url"] = "https://example.org"
    if fault == "required-step":
        job["steps"][2]["conclusion"] = "skipped"
    if fault == "permissions":
        doc[ROOT + "/rules/branches/main"][-1]["parameters"]["required_status_checks"][
            0
        ]["integration_id"] = 99
    if fault == "settings":
        checks["total_count"] = 2
    if fault == "event":
        run["event"] = "push"
    if fault == "attempt":
        run["run_attempt"] = 2
    if fault == "job":
        job["id"] = 123
    if fault == "labels":
        job["labels"] = ["self-hosted"]
    if fault == "path":
        run["path"] = ".github/workflows/other.yml"

    def check():
        return cat.inspect(f.repo, f.state, KEY, 3, f.read, merged=merged)

    if fault:
        with pytest.raises(Hold):
            check()
    else:
        observation = check()
        assert (
            observation["issuer"] == api.ACTIONS and observation["check"]["run"] == 51
        )
        if merged:
            assert observation["merged"] == MERGE and observation["push"]["run"] == 52


@pytest.mark.parametrize("fault", ["parent", "signature", "tree", "push", "branch"])
def test_post_merge_has_its_own_evidence(monkeypatch, fault):
    f = catalog(monkeypatch, True)
    commit = f.objects[ROOT + "/commits/" + MERGE]
    if fault == "parent":
        commit["parents"] = [{"sha": HEAD}]
    if fault == "signature":
        commit["commit"]["verification"]["reason"] = "unsigned"
    if fault == "tree":
        commit["commit"]["tree"]["sha"] = HEAD
    if fault == "push":
        f.objects[ROOT + "/actions/runs/52"]["conclusion"] = "failure"
    if fault == "branch":
        f.objects[ROOT + "/actions/runs/52"]["head_branch"] = "feature"
    with pytest.raises(Hold):
        cat.inspect(f.repo, f.state, KEY, 3, f.read, merged=True)


def test_no_orphaned_or_replaced_listing(monkeypatch):
    f = catalog(monkeypatch, True)
    newer = "2" * 40
    f.objects[ROOT + "/git/ref/heads/main"]["object"]["sha"] = newer
    f.objects[ROOT + "/git/trees/" + newer] = deepcopy(
        f.objects[ROOT + "/git/trees/" + MERGE]
    )
    comparison = {"status": "ahead", "merge_base_commit": {"sha": MERGE}}
    f.objects[ROOT + "/compare/" + MERGE + "..." + newer + "?per_page=1"] = comparison

    def verify():
        return cat.inspect(f.repo, f.state, KEY, 3, f.read, merged=True)

    assert verify()["merged"] == MERGE
    comparison["status"] = "diverged"
    with pytest.raises(Hold):
        verify()
    comparison["status"] = "ahead"
    f.objects[ROOT + "/git/trees/" + newer] = f.objects[ROOT + "/git/trees/" + OTHER]
    with pytest.raises(Hold):
        verify()
