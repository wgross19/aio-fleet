import base64
import os
from copy import deepcopy
from unittest.mock import MagicMock

import pytest
from test_release_chain import BASE, BOT, FIRST, INTERMEDIATE, PR_TREES, setup
from test_release_gate import settings

from aio_fleet import release_api as api
from aio_fleet import release_controller as control
from aio_fleet.journal import git
from aio_fleet.promotion import Hold

REPO = "wgross19/fastcrw-aio"
KEY = "2" * 64
TOKEN = "fake-test-token-only"


@pytest.mark.parametrize(
    "repo,app", [(REPO, api.ISSUER), (api.CATALOG, api.ISSUER), (api.REPOSITORY, 989)]
)
def test_installation_scope_is_exact(repo, app, monkeypatch):
    monkeypatch.setattr(api, "_create_jwt", lambda issuer, key: "signed")
    expected = {"contents": "write"}
    if repo != api.REPOSITORY:
        expected["pull_requests"] = "write"
    result = {
        "repositories": [{"full_name": repo}],
        "permissions": {**expected, "metadata": "read"},
        "token": TOKEN,
    }

    def call(jwt, method, path, payload):
        assert (jwt, method, path) == (
            "signed",
            "POST",
            "/app/installations/12/access_tokens",
        )
        assert payload == {
            "repositories": [repo.split("/")[1]],
            "permissions": expected,
        }
        return result

    assert api.installation(app, 12, "key", repo, call=call) == TOKEN
    result["permissions"]["actions"] = "write"
    with pytest.raises(Hold, match="scope"):
        api.installation(app, 12, "key", repo, call=call)
    result["permissions"] = expected
    result["repositories"].append({"full_name": "foreign/repo"})
    with pytest.raises(Hold, match="scope"):
        api.installation(app, 12, "key", repo, call=call)
    with pytest.raises(Hold, match="role"):
        api.installation(
            api.ISSUER if repo == api.REPOSITORY else 989, 12, "key", repo, call=call
        )


def test_git_credential_scope_and_revocation(monkeypatch):
    monkeypatch.setattr(api, "check_root", lambda: None)
    monkeypatch.setattr(api, "installation", lambda *a: TOKEN)
    revoked = []
    monkeypatch.setattr(api, "request", lambda *a: revoked.append(a))
    monkeypatch.setenv("FLEET_LEDGER_PRIVATE_KEY", "private")
    monkeypatch.setenv("FLEET_EDITOR_KEY", "editor")
    with pytest.raises(Hold, match="unexpected"), api.ledger_access(settings()):
        assert "FLEET_LEDGER_PRIVATE_KEY" not in os.environ
        env = api.GIT_SESSION.get()
        assert "FLEET_EDITOR_KEY" not in env and "GH_TOKEN" not in env
        value = base64.b64encode(("x-access-token:" + TOKEN).encode()).decode()
        for suffix in ("", ".git"):
            assert (
                git(
                    "config",
                    "--get-urlmatch",
                    "http.extraheader",
                    "https://github.com/" + api.REPOSITORY + suffix,
                )
                == "AUTHORIZATION: basic " + value
            )
        for url in (
            "https://github.com/wgross19/fastcrw-aio",
            "https://github.com/wgross19/aio-fleet-copy",
            "https://example.org/",
        ):
            assert not git(
                "config", "--get-urlmatch", "http.extraheader", url, allowed=(0, 1)
            )
        raise Hold("unexpected")
    assert api.GIT_SESSION.get() is None
    assert revoked == [(TOKEN, "DELETE", "/installation/token")]


@pytest.mark.parametrize(
    "fault",
    [
        "",
        "interrupted-before-pr",
        "wrong-bot",
        "wrong-head",
        "other-app",
        "moved-base",
        "unsigned",
        "wrong-tree-id",
        "file",
        "duplicate",
    ],
)
def test_create_exact_head_and_idempotent_replay(fault):
    c = setup()
    branch = api.branch(KEY, "source")
    root = "/repos/" + REPO
    changes = control.chain.generate(c.repo, c.entry, BASE, "source", c.read)
    state = {"head": None, "prs": []}
    writes = []

    def call(method, path, data=None, **kwargs):
        if method == "GET":
            if "/git/ref/heads/" in path:
                if state["head"] is None:
                    assert kwargs["missing"]
                    return None
                return {"object": {"sha": state["head"]}}
            assert (
                path == root + "/pulls?state=all&head=wgross19:" + branch + "&base=main"
            )
            return state["prs"]
        writes.append(path)
        if path == root + "/git/refs":
            assert data == {"ref": "refs/heads/" + branch, "sha": BASE}
            state["head"] = BASE
            return {}
        if path == "/graphql":
            request = data["variables"]["input"]
            assert request["branch"] == {
                "repositoryNameWithOwner": REPO,
                "branchName": branch,
            }
            assert request["expectedHeadOid"] == BASE
            assert request["fileChanges"] == {
                "additions": [
                    {
                        "path": "Dockerfile",
                        "contents": base64.b64encode(changes["Dockerfile"]).decode(),
                    }
                ]
            }
            state["head"] = FIRST
            return {"data": {"createCommitOnBranch": {"commit": {"oid": FIRST}}}}
        assert method == "POST" and path == root + "/pulls"
        row = c.read(c.root + "/pulls/1")
        row.update(state="open", merged=False)
        row["head"]["ref"] = branch
        state["prs"].append(row)
        return row

    def prepare():
        return api.pull(
            REPO,
            BASE,
            KEY,
            "source",
            changes,
            "title",
            "body",
            call,
            lambda sha: control.expected_head(REPO, BASE, changes, sha, c.read),
            main=lambda _: BASE,
        )

    if fault == "interrupted-before-pr":
        # The signed commit landed, but GitHub echoed its commit ID during
        # verification. Recover using that same head without a second write.
        tree = c.objects[c.root + "/git/trees/" + PR_TREES[FIRST]]
        tree["sha"] = FIRST
        with pytest.raises(Hold, match="unexpected proposal tree"):
            prepare()
        assert state == {"head": FIRST, "prs": []}
        assert writes == [root + "/git/refs", "/graphql"]
        tree["sha"] = PR_TREES[FIRST]
    assert prepare() == (1, FIRST)
    row = state["prs"][0]
    if fault == "wrong-bot":
        row["user"]["id"] = 123
    if fault == "wrong-head":
        row["head"]["sha"] = INTERMEDIATE
    if fault == "other-app":
        row["head"]["repo"]["full_name"] = "wrong/repo"
    if fault == "moved-base":
        row["base"]["sha"] = INTERMEDIATE
    if fault == "unsigned":
        c.objects[c.root + "/commits/" + FIRST]["commit"]["verification"][
            "verified"
        ] = False
    if fault == "wrong-tree-id":
        c.objects[c.root + "/git/trees/" + PR_TREES[FIRST]]["sha"] = FIRST
    if fault == "file":
        changes["Dockerfile"] += b"another line"
    if fault == "duplicate":
        state["prs"].append(deepcopy(row))
    if fault and fault != "interrupted-before-pr":
        with pytest.raises(Hold):
            prepare()
    else:
        assert prepare() == (1, FIRST)
    assert writes == [root + "/git/refs", "/graphql", root + "/pulls"]


@pytest.mark.parametrize(
    "fault",
    ["", "foreign", "bad-check", "stale", "branch", "failed", "head", "unconfirmed"],
)
def test_exact_squash(fault):
    c = setup()
    c.objects[c.root + "/git/ref/heads/main"]["object"]["sha"] = BASE
    pr = c.objects[c.root + "/pulls/1"]
    pr.update(state="open", merged=False)
    pr["head"]["ref"] = api.branch(KEY, "source")
    proposal = control.chain.proposal(c.repo, c.entry, BASE, "source", 1, c.read)
    if fault == "foreign":
        pr["user"] = {**BOT, "login": "unknown"}
    if fault == "bad-check":
        proposal["checked_sha"] = BASE
    if fault == "branch":
        pr["head"]["ref"] = "arbitrary"
    if fault == "head":
        pr["head"]["sha"] = BASE
    calls = []

    def call(method, path, payload=None):
        assert path.startswith("/repos/" + REPO + "/pulls/1")
        if method == "GET":
            return pr
        calls.append(payload)
        assert method == "PUT" and path.endswith("/merge")
        assert payload == {
            "merge_method": "squash",
            "sha": FIRST,
            "commit_title": "title",
        }
        return {"merged": fault != "failed", "sha": INTERMEDIATE}

    def main(_):
        if calls:
            return BASE if fault == "unconfirmed" else INTERMEDIATE
        return INTERMEDIATE if fault == "stale" else BASE

    def merge():
        return api.merge(REPO, proposal, KEY, "source", call, "title", main=main)

    if fault:
        with pytest.raises(Hold):
            merge()
    else:
        assert merge() == INTERMEDIATE
    assert len(calls) == int(fault in ("", "failed", "unconfirmed"))


@pytest.mark.parametrize(
    "path",
    [
        "https://example.com",
        "/../escape",
        "/foo bar",
        "//example.com/%20",
        "/repo\nmore",
    ],
)
def test_invalid_route_stops_before_network(path):
    with pytest.raises(Hold):
        api.request("example", "POST", path)


@pytest.mark.parametrize("resource", ["git/ref/tags/", "releases/tags/"])
def test_only_confirmed_github_absence_is_missing(monkeypatch, resource):
    client = MagicMock()
    monkeypatch.setattr(api.http.client, "HTTPSConnection", lambda *a, **kw: client)
    response = client.getresponse.return_value.__enter__.return_value
    path = f"/repos/{REPO}/{resource}v1.2.3-aio.1"

    def read(status, body, media="application/json; charset=utf-8"):
        response.status = status
        response.getheader.return_value = media
        response.read.side_effect = lambda limit: body[:limit]
        return api.request(TOKEN, "GET", path, missing=True)

    absent = b'{"message":"Not Found","status":"404"}'
    assert read(404, absent) is None
    assert read(200, b'{"id":1}') == {"id": 1}
    for body in (
        b"",
        b"null",
        b"<html>Not Found</html>",
        b'{"message":"Not Found"}',
        b'{"message":"Unavailable","status":"404"}',
        b'{"message":"Not Found","status":"404","status":"404"}',
        absent + b" " * 8192,
    ):
        with pytest.raises(Hold):
            read(404, body)
    with pytest.raises(Hold):
        read(404, absent, "text/html")
    for status, body in ((200, b"null"), (204, b""), (403, absent), (503, absent)):
        with pytest.raises(Hold):
            read(status, body)
