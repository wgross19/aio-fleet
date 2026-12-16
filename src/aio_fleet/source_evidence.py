"""Read-only verification of an open source update against a trusted frozen plan.

Never run the app checkout or accept a plan from the app PR. Check again
under the release lock before any write. This module has no merge authority.
"""

import argparse
import base64
import json
from pathlib import Path

from aio_fleet.checks import CHECK_NAME, check_external_id
from aio_fleet.manifest import load_manifest
from aio_fleet.source_preview import PINS, SHA, verify
from aio_fleet.upstream import http_json

BOT = 318441918
ISSUER = 4643060


def bot(user):
    return (
        user["id"] == BOT
        and user["login"] == "aio-fleet[bot]"
        and user["type"] == "Bot"
    )


def verified_check(repo, sha, event, read):
    root = "https://api.github.com/repos/" + repo.github_repo
    result = read(f"{root}/commits/{sha}/check-runs?filter=latest&per_page=100")
    checks = [c for c in result["check_runs"] if c["name"] == CHECK_NAME]
    if result["total_count"] != len(result["check_runs"]) or len(checks) != 1:
        raise ValueError("Incomplete or ambiguous check evidence")
    check = checks[0]
    if (
        check["app"]["id"] != ISSUER
        or check["head_sha"] != sha
        or check.get("external_id") != check_external_id(repo, sha=sha, event=event)
        or type(check.get("id")) is not int
        or check["id"] <= 0
        or check["status"] != "completed"
        or check["conclusion"] != "success"
    ):
        raise ValueError("Expected Fleet check has not passed on this head")
    return check


def verify_merge(repo, proposal, read=http_json):
    """Recheck a trusted, previously validated PR immediately after its merge.

    The caller holds the channel lock. Never load the proposal from an app.
    Neither GitHub's merge flag nor a successful pre-merge check qualifies
    the resulting commit on its own.
    """
    return _merged(repo, proposal, read, None)


def _merged(repo, proposal, read, tip):
    """Only the contiguous release-chain verifier may check an intermediate merge."""
    number = proposal["number"]
    base, head = proposal["base"], proposal["sha"]
    if (
        repo.name not in PINS
        or repo.github_repo != "wgross19/" + repo.name
        or repo.raw.get("public") is not True
        or repo.raw.get("catalog_published") is not True
        or proposal["repo"] != repo.github_repo
        or type(number) is not int
        or number < 1
        or not all(SHA.fullmatch(v) for v in (base, head))
        or base == head
        or proposal.get("merged_sha") is not None
        or proposal.get("status") != "success"
        or proposal.get("issuer") != ISSUER
        or proposal.get("checked_sha") != head
        or any(
            proposal.get(k) is not True
            for k in ("verified_bot", "allowed_diff", "current_base")
        )
    ):
        raise ValueError("Unverified pre-merge observation")
    root = "https://api.github.com/repos/" + repo.github_repo
    pr = read(f"{root}/pulls/{number}")
    merged = pr.get("merge_commit_sha")
    if (
        pr["state"] != "closed"
        or pr["merged"] is not True
        or not bot(pr["user"])
        or pr["number"] != number
        or pr["base"]["ref"] != "main"
        or pr["base"]["sha"] != base
        or pr["head"]["sha"] != head
        or any(
            pr[key]["repo"]["full_name"] != repo.github_repo for key in ("base", "head")
        )
        or not isinstance(merged, str)
        or not SHA.fullmatch(merged)
        or merged in (base, head)
    ):
        raise ValueError("Merged PR identity mismatch")

    def check_main():
        if read(root + "/git/ref/heads/main")["object"]["sha"] != (
            merged if tip is None else tip
        ):
            raise ValueError("Main moved after merge")

    check_main()
    original = read(f"{root}/commits/{head}")
    result = read(f"{root}/commits/{merged}")
    tree = original["commit"]["tree"]["sha"]
    signature = result["commit"]["verification"]
    if (
        original["sha"] != head
        or result["sha"] != merged
        or not SHA.fullmatch(tree)
        or result["commit"]["tree"]["sha"] != tree
        or [p["sha"] for p in result["parents"]] not in ([base], [base, head])
        or signature["verified"] is not True
        or signature["reason"] != "valid"
    ):
        raise ValueError("Merge signature, tree or parents changed")
    if verified_check(repo, head, "pull_request", read)["id"] != proposal["check_id"]:
        raise ValueError("PR check changed after validation")
    check = verified_check(repo, merged, "push", read)
    check_main()
    return dict(
        proposal,
        merged_sha=merged,
        merged_tree=tree,
        merged_check_sha=check["head_sha"],
        merged_check_id=check["id"],
        merged_issuer=check["app"]["id"],
        merged_status=check["conclusion"],
        merged_external_id=check["external_id"],
    )


def collect(repo, entry, number, read=http_json):
    if (
        repo.name not in PINS
        or repo.github_repo != "wgross19/" + repo.name
        or repo.raw.get("public") is not True
        or repo.raw.get("catalog_published") is not True
        or type(number) is not int
        or number < 1
        or not entry["plan"]["candidate"]
    ):
        raise ValueError("Missing public candidate")
    root = "https://api.github.com/repos/" + repo.github_repo

    def identity():
        pr = read(f"{root}/pulls/{number}")
        base, head = pr["base"], pr["head"]
        if (
            pr["state"] != "open"
            or pr["draft"] is not False
            or not bot(pr["user"])
            or pr["commits"] != 1
            or pr["changed_files"] != 1
            or base["ref"] != "main"
            or any(
                ref["repo"]["full_name"] != repo.github_repo
                or not SHA.fullmatch(ref["sha"])
                for ref in (base, head)
            )
            or read(root + "/git/ref/heads/main")["object"]["sha"] != base["sha"]
        ):
            raise ValueError("Untrusted PR or stale base")
        return base["sha"], head["sha"]

    def dockerfile(sha):
        tree = read(f"{root}/git/trees/{sha}")
        if tree["truncated"] is not False:
            raise ValueError("Incomplete source tree")
        files = {
            item["path"]: (item["mode"], item["type"], item["sha"])
            for item in tree["tree"]
        }
        mode, kind, blob = files.pop("Dockerfile")
        if mode != "100644" or kind != "blob" or not SHA.fullmatch(blob):
            raise ValueError("Unexpected Dockerfile type")
        data = read(f"{root}/git/blobs/{blob}")
        if data["sha"] != blob or data["encoding"] != "base64":
            raise ValueError("Invalid source blob")
        content = base64.b64decode("".join(data["content"].splitlines()), validate=True)
        if len(content) != data["size"]:
            raise ValueError("Incomplete source blob")
        return files, content

    base, head = identity()
    commit = read(f"{root}/commits/{head}")
    signature = commit["commit"]["verification"]
    if (
        commit["sha"] != head
        or [p["sha"] for p in commit["parents"]] != [base]
        or not bot(commit["author"])
        or commit["committer"]["id"] != 19864447
        or commit["committer"]["login"] != "web-flow"
        or signature["verified"] is not True
        or signature["reason"] != "valid"
    ):
        raise ValueError("Unexpected parent or unverified bot signature")
    before, original = dockerfile(base)
    after, changed = dockerfile(head)
    if before != after:
        raise ValueError("Unrelated source changes")
    digest = verify(repo, entry, base, base, original, {"Dockerfile": changed})
    check = verified_check(repo, head, "pull_request", read)
    if identity() != (base, head):
        raise ValueError("PR moved during verification")
    return {
        "repo": repo.github_repo,
        "number": number,
        "base": base,
        "sha": head,
        "transaction": entry["id"],
        "dockerfile_sha256": digest,
        "check_id": check["id"],
        "issuer": ISSUER,
        "checked_sha": head,
        "status": "success",
        "verified_bot": True,
        "allowed_diff": True,
        "current_base": True,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", choices=sorted(PINS))
    parser.add_argument("number", type=int)
    parser.add_argument("journal", type=Path)
    args = parser.parse_args()
    app = load_manifest(Path("fleet.yml")).repo(args.app)
    print(
        json.dumps(
            collect(
                app, json.loads(args.journal.read_text())["apps"][args.app], args.number
            ),
            indent=2,
        )
    )
