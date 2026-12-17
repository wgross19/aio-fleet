"""Signed, exact-file catalog proposals and independent PR and push verification."""

import re

from aio_fleet import release_api as api
from aio_fleet import release_chain as chain
from aio_fleet import source_evidence as source
from aio_fleet.hosted_receipts import positive
from aio_fleet.journal import transaction
from aio_fleet.promotion import Hold
from aio_fleet.qualified_transfer import digest
from aio_fleet.release_chain import CATALOG, blob_id, file_at, github, oid, tip, tree
from aio_fleet.upstream import http_json

ROOT = github(CATALOG)
CATALOG_ID = 1337527161
VALIDATOR_ID = 336439182
VALIDATOR = ".github/workflows/validate-catalog.yml"
VALIDATOR_BLOB = "65c7eec2e0b4548b4612ad8f7f6b44091a09c65f"
RULE = 29607972
STEPS = (
    "Checkout catalog",
    "Checkout aio-fleet",
    "Install aio-fleet",
    "Validate catalog",
    "Audit catalog quality",
)


def protection(ref, read=http_json):
    applied = [
        r for r in read(ROOT + "/rules/branches/main") if r["ruleset_id"] == RULE
    ]
    if not {
        "deletion",
        "non_fast_forward",
        "pull_request",
        "required_status_checks",
    }.issubset(r["type"] for r in applied) or not any(
        c["context"] == "validate-catalog" and c["integration_id"] == api.ACTIONS
        for r in applied
        if r["type"] == "required_status_checks"
        for c in r["parameters"]["required_status_checks"]
    ):
        raise Hold("Catalog branch protections changed")
    _, root = tree(CATALOG, ref, read)
    files = directory(root, ".github", read)
    validator = file_at(CATALOG, files, "workflows/validate-catalog.yml", read)
    if blob_id(validator) != VALIDATOR_BLOB:
        raise Hold("Review the new catalog validation workflow")


def directory(files, key, read):
    mode, kind, ref = files[key]
    actual, rows = tree(CATALOG, ref, read)
    if (mode, kind, ref) != ("040000", "tree", actual):
        raise Hold("Unexpected catalog directory")
    return rows


def assets(repo, state, base, read=http_json, *, served=False):
    """Read only the reviewed paths. Never copy files from a local app checkout."""
    values = chain.assets(repo, state["main_sha"], read)
    snapshot = state["catalog_assets"]
    _, files = tree(CATALOG, base, read)
    if set(snapshot) != set(values):
        raise Hold("Catalog requirements changed")
    for path, data in values.items():
        row = snapshot[path]
        if row["after"] != blob_id(data) or row[
            "after" if served else "before"
        ] != blob_id(file_at(CATALOG, files, path, read)):
            raise Hold("Catalog asset drift")
    return values


def edits(repo, state, base, read=http_json):
    contents = assets(repo, state, base, read)
    result = {
        k: v
        for k, v in contents.items()
        if blob_id(v) != state["catalog_assets"][k]["before"]
    }
    if repo.name + ".xml" not in result:
        raise Hold("No release XML update")
    return result


def signed(base, head, changes, read=http_json):
    commit = read(ROOT + "/commits/" + oid(head))
    signature = commit["commit"]["verification"]
    if (
        head == base
        or commit["sha"] != head
        or not source.bot(commit["author"])
        or commit["committer"]["id"] != 19864447
        or commit["committer"]["login"] != "web-flow"
        or signature["verified"] is not True
        or signature["reason"] != "valid"
        or [p["sha"] for p in commit["parents"]] != [base]
    ):
        raise Hold("Untrusted signed catalog head")
    _, before = tree(CATALOG, base, read)
    tree_id = commit["commit"]["tree"]["sha"]
    identity, after = tree(CATALOG, tree_id, read)
    icons = directory(before, "icons", read)
    for path, data in changes.items():
        target = before
        if path.startswith("icons/"):
            path = path.removeprefix("icons/")
            target = icons
        if (
            "/" in path
            or target[path][:2] != ("100644", "blob")
            or target[path][2] == blob_id(data)
        ):
            raise Hold("Unexpected or empty catalog change")
        target[path] = ("100644", "blob", blob_id(data))
    if directory(after, "icons", read) != icons:
        raise Hold("Unexpected icon directory changes")
    before["icons"] = after["icons"]
    if before != after or identity != tree_id:
        raise Hold("Unexpected catalog tree or file modes")
    return identity


def check(sha, event, branch, read=http_json):
    """Require the specific completed Actions job behind the protected context."""
    if event not in ("pull_request", "push") or (branch == "main") != (event == "push"):
        raise Hold("Wrong catalog event")
    rows = read(
        ROOT + "/commits/" + oid(sha) + "/check-runs?filter=latest&per_page=100"
    )
    found = [c for c in rows["check_runs"] if c["name"] == "validate-catalog"]
    if rows["total_count"] != len(rows["check_runs"]) or len(found) != 1:
        raise Hold("Missing or ambiguous catalog check")
    result = found[0]
    number = positive(result["id"])
    link = re.fullmatch(
        "https://github.com/"
        + CATALOG
        + r"/actions/runs/([1-9][0-9]*)/job/"
        + str(number),
        result["details_url"],
    )
    if (
        not link
        or result["head_sha"] != sha
        or result["app"]["id"] != api.ACTIONS
        or result["status"] != "completed"
        or result["conclusion"] != "success"
    ):
        raise Hold("Wrong catalog check issuer or unsuccessful result")
    run = positive(int(link[1]))
    path = ROOT + f"/actions/runs/{run}"
    workflow = read(path)
    if (
        workflow["id"] != run
        or workflow["workflow_id"] != VALIDATOR_ID
        or workflow["path"] != VALIDATOR
        or workflow["event"] != event
        or workflow["head_sha"] != sha
        or workflow["head_branch"] != branch
        or workflow["status"] != "completed"
        or workflow["conclusion"] != "success"
        or workflow["run_attempt"] != 1
        or any(
            workflow[k]["full_name"] != CATALOG or workflow[k]["id"] != CATALOG_ID
            for k in ("repository", "head_repository")
        )
    ):
        raise Hold("Untrusted catalog validation run")
    jobs = read(path + "/attempts/1/jobs?per_page=100")
    if jobs["total_count"] != 1 or len(jobs["jobs"]) != 1:
        raise Hold("Ambiguous catalog job")
    job = jobs["jobs"][0]
    if (
        job["id"] != number
        or job["run_id"] != run
        or job["run_attempt"] != 1
        or job["name"] != "validate-catalog"
        or job["head_sha"] != sha
        or job["status"] != "completed"
        or job["conclusion"] != "success"
        or job["runner_group_name"] != "GitHub Actions"
        or job["labels"] != ["ubuntu-latest"]
        or any(
            s["status"] != "completed" or s["conclusion"] != "success"
            for s in job["steps"]
        )
        or tuple(s["name"] for s in job["steps"] if s["name"] in STEPS) != STEPS
    ):
        raise Hold("Incomplete or incorrect catalog validation")
    return {"run": run, "job": number, "head": sha}


def branch_key(key, base):
    # If another app lands first, prepare a fresh signed branch on the new base.
    return transaction({"reservation": key, "base": oid(base)})


def create(repo, state, key, call, expected, read=http_json):
    base = tip(CATALOG, read)
    protection(base, read)
    changes = edits(repo, state, base, read)
    if expected != {
        "base": base,
        "changes": {k: digest(v) for k, v in changes.items()},
    }:
        raise Hold("Catalog changed after approval")
    return api.pull(
        CATALOG,
        base,
        branch_key(key, base),
        "catalog",
        changes,
        title(repo, state),
        "Sync the verified release template and icon from the checked application commit. Require catalog validation before merging.",
        call,
        lambda head: signed(base, head, changes, read),
        main=lambda r: tip(r, read),
    )


def title(repo, state):
    return f"chore(catalog): sync {repo.name} {state['version']}"


def inspect(repo, state, key, number, read=http_json, *, merged=False):
    pr = read(ROOT + f"/pulls/{positive(number)}")
    base, head = oid(pr["base"]["sha"]), oid(pr["head"]["sha"])
    branch = api.branch(branch_key(key, base), "catalog")
    current = tip(CATALOG, read)
    if (
        pr["number"] != number
        or pr["state"] != ("closed" if merged else "open")
        or pr["merged"] is not merged
        or pr["draft"] is not False
        or pr["commits"] != 1
        or not source.bot(pr["user"])
        or pr["base"]["ref"] != "main"
        or pr["head"]["ref"] != branch
        or any(pr[k]["repo"]["full_name"] != CATALOG for k in ("base", "head"))
        or (not merged and base != current)
    ):
        raise Hold("Catalog PR does not match the release")
    protection(current, read)
    changes = edits(repo, state, base, read)
    if len(changes) != pr["changed_files"]:
        raise Hold("Catalog file count mismatch")
    expected = signed(base, head, changes, read)
    observed = check(head, "pull_request", branch, read)
    result = {
        "repo": CATALOG,
        "number": number,
        "base": base,
        "sha": head,
        "checked_sha": head,
        "status": "success",
        "issuer": api.ACTIONS,
        "verified_bot": True,
        "current_base": True,
        "allowed_diff": True,
        "check": observed,
        "tree": expected,
        "files": {k: digest(v) for k, v in changes.items()},
    }
    if merged:
        sha = oid(pr["merge_commit_sha"])
        commit = read(ROOT + "/commits/" + sha)
        signature = commit["commit"]["verification"]
        if (
            sha in (base, head)
            or commit["sha"] != sha
            or commit["commit"]["tree"]["sha"] != expected
            or signature["verified"] is not True
            or signature["reason"] != "valid"
            or [p["sha"] for p in commit["parents"]] != [base]
        ):
            raise Hold("Catalog squash commit differs from approved tree")
        if current != sha:
            later = read(ROOT + "/compare/" + sha + "..." + current + "?per_page=1")
            if later["status"] != "ahead" or later["merge_base_commit"]["sha"] != sha:
                raise Hold("Catalog merge is no longer on main")
        push = check(sha, "push", "main", read)
        if push["run"] == observed["run"] or push["job"] == observed["job"]:
            raise Hold("Reused validation after catalog merge")
        assets(repo, state, current, read, served=True)
        result.update(merged=sha, merged_at=pr["merged_at"], push=push)
    if (
        tip(CATALOG, read) != current
        or read(ROOT + f"/pulls/{number}")["head"]["sha"] != head
    ):
        raise Hold("Catalog changed during verification")
    return result
