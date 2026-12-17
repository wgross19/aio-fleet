from contextlib import contextmanager
from copy import deepcopy

import pytest
from test_production_publish import FLEET
from test_release_chain import BOT, MAIN, sample
from test_release_smoke import distributed

from aio_fleet import release_dispatch as dispatch
from aio_fleet import release_listing as rl
from aio_fleet import release_origin as origin
from aio_fleet.journal import transaction
from aio_fleet.promotion import Hold
from aio_fleet.release_ledger import Ledger


class Releases:
    def __init__(self, repo, wanted):
        self.wanted = wanted
        self.repo = repo.github_repo
        self.ref = self.doc = None
        self.writes = 0
        self.lost = False
        self.latest = None

    def __call__(self, method, path, body=None, *, missing=False):
        root = "/repos/" + self.repo
        version = self.wanted["tag_name"]
        if method == "POST":
            assert self.doc is None and path == root + "/releases"
            assert body == {
                **self.wanted,
                "generate_release_notes": False,
                "make_latest": "true",
            }
            self.writes += 1
            self.ref = {
                "ref": "refs/tags/" + version,
                "object": {"sha": self.wanted["target_commitish"], "type": "commit"},
            }
            self.doc = {
                **body,
                "id": 415,
                "author": deepcopy(BOT),
                "assets": [],
                "html_url": "https://github.com/"
                + self.repo
                + "/releases/tag/"
                + version,
                "published_at": "2026-12-15T12:34:01Z",
            }
            self.latest = deepcopy(self.doc)
            if self.lost:
                raise TimeoutError
            return self.doc
        assert method == "GET"
        if path == root + "/git/ref/tags/" + version:
            assert missing
            return self.ref
        if path == root + "/releases/latest":
            return self.latest
        assert path == root + "/releases/tags/" + version and missing
        return self.doc


@pytest.mark.parametrize(
    "fault",
    [
        "",
        "tag",
        "orphan",
        "head",
        "author",
        "body",
        "tag_name",
        "draft",
        "prerelease",
        "assets",
        "target_commitish",
        "latest",
        "html_url",
        "published_at",
        "lost",
    ],
)
def test_create_and_reconcile_release(monkeypatch, fault):
    repo, entry, _ = sample()
    wanted = rl.expected(repo, entry, {"version": "v1.2.3-aio.1", "main_sha": MAIN})
    assert "v1.2.3" in wanted["body"] and "/blob/" + MAIN + "/" in wanted["body"]
    mock = Releases(repo, wanted)

    def create():
        return rl.release(repo, wanted, mock, create=True)

    monkeypatch.setattr(
        rl.chain, "tip", lambda _: MAIN if fault != "head" else "f" * 40
    )
    assert rl.release(repo, wanted, mock) is None
    assert not mock.writes
    if fault == "head":
        with pytest.raises(Hold):
            create()
        assert not mock.writes
        return
    if fault == "lost":
        mock.lost = True
        with pytest.raises(TimeoutError):
            create()
    assert create()["source"] == MAIN
    if fault == "tag":
        mock.ref["object"]["sha"] = "e" * 40
    elif fault == "orphan":
        mock.doc = None
    elif fault == "author":
        mock.doc["author"]["id"] = 456
    elif fault == "latest":
        mock.latest["id"] = 45
    elif fault == "assets":
        mock.doc["assets"] = [{"name": "unknown"}]
    elif fault == "published_at":
        mock.doc["published_at"] = "2026-12-15T15:34:00"
    elif fault not in ("", "lost"):
        mock.doc[fault] = "different"
    if fault and fault != "lost":
        with pytest.raises(Hold):
            create()
    else:
        assert create()["id"] == 415
    assert mock.writes == 1


def test_release_token_and_revoke(monkeypatch):
    repo = "wgross19/fastcrw-aio"
    calls = []
    monkeypatch.setattr(rl.api, "_create_jwt", lambda *_: "jwt")

    def install(jwt, method, path, body):
        assert body["permissions"] == {"contents": "write"}
        return {
            **body,
            "repositories": [{"full_name": repo}],
            "token": "example-offline-token",
        }

    token = rl.api.installation(
        rl.api.ISSUER, 1, "test", repo, release_only=True, call=install
    )
    monkeypatch.setattr(
        rl.api, "installation", lambda *a, **kw: token if kw["release_only"] else None
    )
    monkeypatch.setattr(rl.api, "request", lambda *a: calls.append(a))
    monkeypatch.setenv("FLEET_EDITOR_KEY", "key")
    monkeypatch.setenv("FLEET_EDITOR_INSTALLATION", "1")
    with rl.api.editor(repo, lambda: None, release_only=True) as call:
        for method, path in (
            ("DELETE", "/installation/token"),
            ("POST", "/repos/" + repo + "/git/refs"),
            ("POST", "/repos/wgross19/gbrain-aio/releases"),
        ):
            with pytest.raises(Hold):
                call(method, path)
        call("POST", "/repos/" + repo + "/releases", {})
    assert len(calls) == 2 and calls[-1] == (token, "DELETE", "/installation/token")


def test_approved_build_to_publication_and_next_floor(tmp_path, monkeypatch):
    f = distributed(tmp_path, monkeypatch)
    monkeypatch.setattr(rl.public, "observe", lambda *a: None)
    req = lambda op: dispatch.Request(
        f.repo.name,
        op,
        f.key,
        "",
        None,
        None,
        None,
        None,
        3 if op in ("merge-catalog", "finish") else None,
    )
    with pytest.raises(Hold, match="pulls"):
        dispatch.preflight(f.ledger, f.config, FLEET, req("release"))
    data = deepcopy(f.ledger.data)
    data["active"]["records"]["smoke"] = {
        "subject": transaction(f.item),
        "run": {"path": rl.SMOKE, "attempt": 1},
        "receipts": {"dockerhub-amd64": {}, "ghcr-amd64": {}},
    }
    f.ledger._save(data)
    wanted = rl.expected(f.repo, f.entry, f.state)
    github = Releases(f.repo, wanted)
    create = rl.release
    monkeypatch.setattr(
        rl, "release", lambda repo, w, call=github, **k: create(repo, w, call, **k)
    )
    monkeypatch.setattr(
        rl, "prior_releases", lambda r: [f.state["version"], f.source["floor"]]
    )

    @contextmanager
    def editor(repo, guard, *, release_only):
        assert repo == f.repo.github_repo and release_only
        guard()
        yield github

    monkeypatch.setattr(rl.api, "editor", editor)

    def execute(op):
        f.run += 1
        ledger = Ledger(f.repo)
        request = req(op)
        wanted = dispatch.preflight(ledger, f.config, FLEET, request)
        return rl.execute(ledger, f.config, FLEET, f.run, request, wanted)

    assert "GitHub release" in execute("release")
    assert github.writes == 1
    check = Ledger(f.repo)
    assert check.data["active"]["records"]["github_release"]["id"] == 415
    state = rl.public.distributed(check, f.config, f.key)
    with pytest.raises(Hold, match="closing"):
        check.close(
            f.key,
            {
                **state,
                **dict.fromkeys(
                    ("github_release", "published_smoke", "catalog_merge", "ca_feed"),
                    "verified",
                ),
            },
        )
    with pytest.raises(Hold, match="already"):
        execute("release")
    merged = {"merged": "e" * 40, "merged_at": "2026-12-16T02:00:00Z", "number": 3}
    monkeypatch.setattr(rl.catalog, "inspect", lambda *a, **k: merged)
    monkeypatch.setattr(rl.chain, "assets", lambda *a: {})

    def pending(*args):
        raise Hold("Feed pending")

    monkeypatch.setattr(rl.feed, "verify", pending)
    with pytest.raises(Hold, match="pending"):
        execute("finish")
    assert (
        Ledger(f.repo).data == check.data and check.data["floor"] == f.source["floor"]
    )
    count = iter([1, 2, 3, 4, 5])
    monkeypatch.setattr(
        rl.feed, "verify", lambda *a: {"updated": next(count), "listing": "exact"}
    )
    github.latest["id"] = 777
    with pytest.raises(Hold, match="Latest"):
        execute("finish")
    github.latest["id"] = 415
    assert "Verified public release" in execute("finish")
    data = Ledger(f.repo).data
    assert not data["writer"] and data["active"] is None
    assert data["floor"] == f.state["version"] and data["closed"] == f.entry["closed"]
    assert data["last"]["records"]["listing"]["feed"] == {
        "updated": 2,
        "listing": "exact",
    }
    history = origin.current(data)
    assert history["versions"] == [f.state["version"], f.source["floor"]]
    assert history["history"][data["floor"]] == f.state["candidate"]
    assert history["previous"] == dict.fromkeys(("ghcr", "dockerhub"), f.index)
    assert github.writes == 1
