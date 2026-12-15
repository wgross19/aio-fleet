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
