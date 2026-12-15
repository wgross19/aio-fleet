import base64

import pytest
from test_source_preview import case

from aio_fleet import source_evidence as e
from aio_fleet.source_preview import update


def exercise(fault=None):
    repo, entry, base = case("fastcrw-aio")
    original = "c" * 40
    new = "d" * 40
    planned = update(repo, entry, base)
    user = {"login": "aio-fleet[bot]", "type": "Bot", "id": e.BOT}
    seen = 0

    def read(url):
        nonlocal seen
        if "/pulls/" in url:
            seen += 1
            return {
                "state": "open",
                "draft": False,
                "commits": 1,
                "changed_files": 1,
                "user": user,
                "head": {
                    "sha": "f" * 40 if fault == "moved" and seen == 2 else new,
                    "repo": {
                        "full_name": "fork/app" if fault == "fork" else repo.github_repo
                    },
                },
                "base": {
                    "ref": "main",
                    "sha": original,
                    "repo": {"full_name": repo.github_repo},
                },
            }
        if "/git/ref/" in url:
            return {"object": {"sha": new if fault == "stale" else original}}
        if "/git/trees/" in url:
            paths = [
                {
                    "path": "Dockerfile",
                    "mode": "120000" if fault == "symlink" else "100644",
                    "type": "blob",
                    "sha": url[-40:],
                }
            ]
            if fault == "extra" and url.endswith(new):
                paths.append(
                    {"path": "extra", "mode": "100644", "type": "blob", "sha": new}
                )
            return {"tree": paths, "truncated": fault == "truncated"}
        if "/git/blobs/" in url:
            data = base if url.endswith(original) else planned
            if fault == "edit" and url.endswith(new):
                data += b"RUN echo unexpected"
            return {
                "sha": url[-40:],
                "size": len(data),
                "encoding": "base64",
                "content": base64.b64encode(data).decode(),
            }
        if "/check-runs" in url:
            check = {
                "id": 1,
                "external_id": "old"
                if fault == "policy"
                else e.check_external_id(repo, sha=new, event="pull_request"),
                "name": "aio-fleet / required",
                "app": {"id": 0 if fault == "issuer" else e.ISSUER},
                "status": "completed",
                "conclusion": "skipped" if fault == "skipped" else "success",
                "head_sha": original if fault == "wrong-check" else new,
            }
            checks = [check] * (2 if fault == "duplicate" else 1)
            return {"total_count": len(checks), "check_runs": checks}
        assert url.endswith("/commits/" + new)
        return {
            "sha": new,
            "author": user,
            "parents": [{"sha": new if fault == "parent" else original}],
            "committer": {
                "login": "web-flow",
                "id": 0 if fault == "signer" else 19864447,
            },
            "commit": {
                "verification": {"verified": fault != "unsigned", "reason": "valid"}
            },
        }

    return e.collect(repo, entry, 81, read)


def test_source_evidence():
    result = exercise()
    assert result["sha"] == result["checked_sha"] == "d" * 40
    assert result["issuer"] == 4643060 and result["status"] == "success"
    assert "merged_sha" not in result


@pytest.mark.parametrize(
    "fault",
    [
        "moved",
        "fork",
        "stale",
        "symlink",
        "extra",
        "truncated",
        "edit",
        "issuer",
        "policy",
        "skipped",
        "wrong-check",
        "duplicate",
        "parent",
        "signer",
        "unsigned",
    ],
)
def test_reject_untrusted_source(fault):
    with pytest.raises(ValueError):
        exercise(fault)


def merged(fault=None):
    repo, _, _ = case("fastcrw-aio")
    observation = exercise()
    head, base = observation["sha"], observation["base"]
    target, tree = "1" * 40, "2" * 40
    seen = 0

    def read(url):
        nonlocal seen
        if "/pulls/" in url:
            return {
                "number": 81,
                "state": "closed",
                "merged": fault != "closed",
                "user": {
                    "login": "aio-fleet[bot]",
                    "type": "Bot",
                    "id": 0 if fault == "bot" else e.BOT,
                },
                "head": {
                    "repo": {"full_name": repo.github_repo},
                    "sha": base if fault == "head" else head,
                },
                "base": {
                    "repo": {"full_name": repo.github_repo},
                    "sha": base,
                    "ref": "main",
                },
                "merge_commit_sha": target,
            }
        if "/git/ref/" in url:
            seen += 1
            return {
                "object": {"sha": base if fault == "moved" and seen == 2 else target}
            }
        if "/check-runs" in url:
            push = target in url
            sha = target if push else head
            check = {
                "id": 2 if push or fault == "replaced" else 1,
                "name": e.CHECK_NAME,
                "head_sha": sha,
                "app": {"id": 0 if push and fault == "issuer" else e.ISSUER},
                "status": "completed",
                "conclusion": "skipped" if push and fault == "skipped" else "success",
                "external_id": e.check_external_id(
                    repo,
                    sha=sha,
                    event="push" if push and fault != "event" else "pull_request",
                ),
            }
            checks = [] if push and fault == "missing" else [check]
            return {"check_runs": checks, "total_count": len(checks)}
        if url.endswith("/commits/" + head):
            return {"sha": head, "commit": {"tree": {"sha": tree}}}
        assert url.endswith("/commits/" + target)
        parents = [{"sha": head if fault == "parent" else base}]
        if fault == "two-parents":
            parents.append({"sha": head})
        return {
            "sha": target,
            "parents": parents,
            "commit": {
                "verification": {"verified": fault != "unsigned", "reason": "valid"},
                "tree": {"sha": target if fault == "tree" else tree},
            },
        }

    if fault == "untrusted":
        observation["allowed_diff"] = False
    return e.verify_merge(repo, observation, read)


@pytest.mark.parametrize("mode", [None, "two-parents"])
def test_verified_merge(mode):
    result = merged(mode)
    assert result["merged_sha"] == result["merged_check_sha"] == "1" * 40
    assert result["merged_check_id"] == 2 and result["merged_issuer"] == e.ISSUER


@pytest.mark.parametrize(
    "fault",
    [
        "untrusted",
        "closed",
        "bot",
        "head",
        "parent",
        "tree",
        "moved",
        "unsigned",
        "missing",
        "replaced",
        "issuer",
        "event",
        "skipped",
    ],
)
def test_reject_unverified_merge(fault):
    with pytest.raises(ValueError):
        merged(fault)
