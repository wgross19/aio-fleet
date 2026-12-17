"""Narrow GitHub write clients. No shell command, arbitrary URL or app checkout."""

import base64
import http.client
import json
import os
import re
from contextlib import contextmanager

from aio_fleet.github_app import _create_jwt
from aio_fleet.journal import GIT_SESSION
from aio_fleet.promotion import Hold
from aio_fleet.public_release import SHA
from aio_fleet.release_chain import CATALOG, github, oid, tip
from aio_fleet.release_gate import check_root
from aio_fleet.release_owner import REPOSITORY
from aio_fleet.sealed_transfer import _unique
from aio_fleet.source_evidence import ISSUER, bot

ACTIONS = 15368

CREATE = """mutation Create($input:CreateCommitOnBranchInput!) {
  createCommitOnBranch(input:$input) {commit {oid}}
}"""


def request(token, method, path, payload=None, *, missing=False):
    if (
        not token
        or not re.fullmatch(r"/[A-Za-z0-9_./?:&=-]+", path)
        or ".." in path
        or method not in ("GET", "POST", "PUT", "DELETE")
    ):
        raise Hold("Invalid GitHub operation")
    client = http.client.HTTPSConnection("api.github.com", timeout=60)
    try:
        headers = {
            "Authorization": "Bearer " + token,
            "User-Agent": "aio-fleet",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
        }
        client.request(
            method,
            path,
            json.dumps(payload).encode() if payload is not None else None,
            headers,
        )
        with client.getresponse() as response:
            if missing and method == "GET" and response.status == 404:
                raw = response.read(8193)
                media = response.getheader("Content-Type", "").partition(";")[0]
                if len(raw) > 8192 or media.strip().lower() != "application/json":
                    raise Hold("Unconfirmed GitHub absence")
                error = json.loads(raw, object_pairs_hook=_unique)
                if (
                    not isinstance(error, dict)
                    or error.get("message") != "Not Found"
                    or error.get("status") != "404"
                    or set(error) - {"message", "documentation_url", "status"}
                ):
                    raise Hold("Unconfirmed GitHub absence")
                return None
            raw = response.read(4 * 1024**2 + 1)
            if response.status not in (200, 201, 204) or len(raw) > 4 * 1024**2:
                raise Hold(
                    f"GitHub {method} failed ({response.status}). Reconcile before retry."
                )
            result = json.loads(raw, object_pairs_hook=_unique) if raw else {}
            if missing and method == "GET" and (
                response.status != 200 or not isinstance(result, dict) or not result
            ):
                raise Hold("Unconfirmed GitHub lookup")
            return result
    except (OSError, http.client.HTTPException, ValueError):
        raise Hold("Unconfirmed GitHub response") from None
    finally:
        client.close()


def installation(app, number, key, repo, *, call=request, release_only=False):
    """Scope each token to one repository. Never fall back to the workflow identity."""
    github(repo)
    if (
        type(app) is not int
        or app <= 0
        or type(number) is not int
        or number <= 0
        or not key
        or (repo == REPOSITORY) == (app == ISSUER)
        or (release_only and repo in (REPOSITORY, CATALOG))
    ):
        raise Hold("Invalid installation or writer role")
    permissions = {"contents": "write"}
    if repo != REPOSITORY and not release_only:
        permissions["pull_requests"] = "write"
    jwt = _create_jwt(str(app), key)
    record = call(
        jwt,
        "POST",
        f"/app/installations/{number}/access_tokens",
        {"repositories": [repo.split("/")[1]], "permissions": permissions},
    )
    if (
        [r["full_name"] for r in record["repositories"]] != [repo]
        or record["permissions"]
        not in (permissions, {**permissions, "metadata": "read"})
        or not re.fullmatch(r"[A-Za-z0-9_.-]{16,1024}", record["token"])
    ):
        raise Hold("Installation token scope mismatch")
    return record["token"]


@contextmanager
def ledger_access(doc):
    check_root()
    cfg = doc["controller"]
    token = installation(
        cfg["app"],
        cfg["installation"],
        os.environ.pop("FLEET_LEDGER_PRIVATE_KEY"),
        REPOSITORY,
    )
    value = base64.b64encode(("x-access-token:" + token).encode()).decode()
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": "/nonexistent",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_ALLOW_PROTOCOL": "https",
    }
    entries = {
        "http.https://github.com/wgross19/aio-fleet.extraHeader": "AUTHORIZATION: basic "
        + value,
        "http.https://github.com/wgross19/aio-fleet.git.extraHeader": "AUTHORIZATION: basic "
        + value,
        "http.followRedirects": "false",
        "core.hooksPath": "/dev/null",
        "credential.helper": "",
    }
    env["GIT_CONFIG_COUNT"] = str(len(entries))
    for i, (key, v) in enumerate(entries.items()):
        env[f"GIT_CONFIG_KEY_{i}"] = key
        env[f"GIT_CONFIG_VALUE_{i}"] = v
    current = GIT_SESSION.set(env)
    try:
        yield
    finally:
        GIT_SESSION.reset(current)
        request(token, "DELETE", "/installation/token")


@contextmanager
def editor(repo, guard, *, release_only=False):
    if repo == REPOSITORY:
        raise Hold("Release editor cannot target Fleet")
    guard()
    token = installation(
        ISSUER,
        int(os.environ["FLEET_EDITOR_INSTALLATION"]),
        os.environ.pop("FLEET_EDITOR_KEY"),
        repo,
        release_only=release_only,
    )

    def call(method, path, data=None, **kwargs):
        if method != "GET":
            if release_only and (
                method != "POST" or path != "/repos/" + repo + "/releases"
            ):
                raise Hold("Release token only permits a new release")
            guard()
        return request(token, method, path, data, **kwargs)

    try:
        yield call
    finally:
        request(token, "DELETE", "/installation/token")


def branch(key, phase):
    if phase not in ("source", "release", "catalog") or not re.fullmatch(
        "[0-9a-f]{64}", key
    ):
        raise Hold("Invalid publication branch")
    return f"fleet/stable-{key}-{phase}"


def pull(repo, base, key, phase, edits, title, body, call, verify, *, main=tip):
    """Recover a lost branch, commit or PR response without force-pushing."""
    github(repo)
    oid(base)
    app = repo.split("/")[1]
    allowed = {
        "source": {"Dockerfile"},
        "release": {"CHANGELOG.md", "README.md", app + ".xml"},
        "catalog": {f"{a}.xml" for a in ("fastcrw-aio", "gbrain-aio", "honcho-aio")}
        | {"icons/fastcrw-aio.png", "icons/gbrain.png", "icons/honcho.png"},
    }
    if (
        repo == REPOSITORY
        or (phase == "catalog") != (repo == CATALOG)
        or not edits
        or (phase == "catalog" and not set(edits) <= allowed[phase])
        or (phase != "catalog" and set(edits) != allowed[phase])
        or main(repo) != base
    ):
        raise Hold("Unexpected proposal scope or base")
    name = branch(key, phase)
    root = "/repos/" + repo
    ref = root + "/git/ref/heads/" + name
    value = call("GET", ref, missing=True)
    if value is None:
        call("POST", root + "/git/refs", {"ref": "refs/heads/" + name, "sha": base})
        value = call("GET", ref)
    head = oid(value["object"]["sha"])
    if head == base:
        files = [
            {"path": path, "contents": base64.b64encode(edits[path]).decode()}
            for path in sorted(edits)
        ]
        data = {
            "branch": {"repositoryNameWithOwner": repo, "branchName": name},
            "expectedHeadOid": base,
            "message": {"headline": title},
            "fileChanges": {"additions": files},
        }
        result = call(
            "POST", "/graphql", {"query": CREATE, "variables": {"input": data}}
        )
        if result.get("errors"):
            raise Hold("Unconfirmed signed proposal")
        head = oid(result["data"]["createCommitOnBranch"]["commit"]["oid"])
    verify(head)
    if head == base or call("GET", ref)["object"]["sha"] != head or main(repo) != base:
        raise Hold("Proposal changed before opening")
    prs = call("GET", root + "/pulls?state=all&head=wgross19:" + name + "&base=main")
    if not prs:
        prs = [
            call(
                "POST",
                root + "/pulls",
                {"head": name, "base": "main", "title": title, "body": body},
            )
        ]
    if len(prs) != 1:
        raise Hold("Ambiguous release proposal")
    pr = prs[0]
    if (
        pr["state"] != "open"
        or pr["draft"] is not False
        or not bot(pr["user"])
        or pr["head"]["sha"] != head
        or pr["head"]["ref"] != name
        or pr["base"]["sha"] != base
        or pr["base"]["ref"] != "main"
        or type(pr["number"]) is not int
        or pr["number"] <= 0
        or any(pr[k]["repo"]["full_name"] != repo for k in ("base", "head"))
    ):
        raise Hold("Existing proposal is not the expected open PR")
    return pr["number"], head


def merge(repo, proposal, key, phase, call, title, *, main=tip):
    github(repo)
    number = proposal["number"]
    if (
        repo == REPOSITORY
        or (repo == CATALOG) != (phase == "catalog")
        or proposal["repo"] != repo
        or type(number) is not int
        or number <= 0
        or not SHA.fullmatch(proposal["sha"])
        or proposal["checked_sha"] != proposal["sha"]
        or proposal["status"] != "success"
        or proposal["issuer"] != (ACTIONS if repo == CATALOG else ISSUER)
        or any(
            proposal[k] is not True
            for k in ("allowed_diff", "verified_bot", "current_base")
        )
    ):
        raise Hold("Unapproved proposal")
    path = f"/repos/{repo}/pulls/{number}"
    pr = call("GET", path)
    if (
        pr["state"] != "open"
        or pr["draft"] is not False
        or not bot(pr["user"])
        or pr["head"]["sha"] != proposal["sha"]
        or pr["head"]["ref"] != branch(key, phase)
        or pr["base"]["ref"] != "main"
        or pr["base"]["sha"] != proposal["base"]
        or any(pr[k]["repo"]["full_name"] != repo for k in ("base", "head"))
        or main(repo) != proposal["base"]
    ):
        raise Hold("Unexpected PR or moved base")
    result = call(
        "PUT",
        path + "/merge",
        {"sha": proposal["sha"], "merge_method": "squash", "commit_title": title},
    )
    if result["merged"] is not True or main(repo) != oid(result["sha"]):
        raise Hold("Unconfirmed release merge")
    return result["sha"]
