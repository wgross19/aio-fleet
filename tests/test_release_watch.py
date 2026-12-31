from copy import deepcopy
from types import SimpleNamespace

import pytest
import yaml

from aio_fleet import release_watch as watch
from aio_fleet.promotion import Hold

KEY = "a" * 64
BASE = "b" * 40
APP = "gbrain-aio"
DOC = {"channels": {APP: {"route": "sealed"}}}


def pulls(url):
    assert url.startswith(watch.catalog.ROOT + "/pulls?")
    branch = watch.catalog.api.branch(watch.catalog.branch_key(KEY, BASE), "catalog")
    return [
        {
            "head": {"ref": branch},
            "base": {"sha": BASE},
            "merged_at": "date",
            "number": 32,
        }
    ]


def test_delivery_observer_rechecks_without_writing(monkeypatch):
    data = {"active": {"id": KEY, "records": {"github_release": {"id": 1}}}}
    ledger = SimpleNamespace(
        repo=SimpleNamespace(name=APP), head=BASE, data=data, _remote=lambda: BASE
    )
    before = deepcopy(data)
    proof = {"feed": {"listing": "expected", "updated": 10}}
    readings = iter([watch.PendingScan(), Hold("wrong icon"), proof, proof, proof])

    def prepare(current, doc, req):
        assert (current, doc) == (ledger, DOC)
        assert (req.op, req.key, req.catalog) == ("finish", KEY, 32)
        result = next(readings)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(watch.listing, "prepare", prepare)
    assert "Awaiting" in watch.observe(ledger, DOC, pulls)
    with pytest.raises(Hold, match="wrong icon"):
        watch.observe(ledger, DOC, pulls)
    assert "Review finish" in watch.observe(ledger, DOC, pulls)
    assert data == before
    ledger._remote = lambda: "d" * 40
    with pytest.raises(Hold, match="moved"):
        watch.observe(ledger, DOC, pulls)
    data["active"]["records"]["listing"] = {"feed": {"listing": "other", "updated": 8}}
    with pytest.raises(Hold, match="changed"):
        watch.observe(ledger, DOC, pulls)
    data["writer"] = {"run": 1}
    assert "Writer" in watch.observe(ledger, DOC)
    data.update(writer=None, active=None)
    assert "No active" in watch.observe(ledger, DOC)


def test_ambiguous_or_unrelated_pr_never_selected():
    with pytest.raises(Hold):
        watch.merged_number(KEY, lambda url: pulls(url) * 2)
    assert watch.merged_number("b" * 64, pulls) is None


def test_schedule_has_no_delivery_writer():
    with open(".github/workflows/stable-checkpoint.yml") as stream:
        job = yaml.safe_load(stream)["jobs"]["delivery"]
    assert job["permissions"] == {"contents": "read", "actions": "read"}
    assert "environment" not in job and "secrets." not in str(job)
    assert "needs.record.outputs.pending" in job["if"]
    assert "release_dispatch" not in str(job)


def test_no_pending_result_for_a_moved_ledger_or_regressed_listing(monkeypatch):
    records = {"github_release": {"id": 7}}
    ledger = SimpleNamespace(
        repo=SimpleNamespace(name=APP),
        head=BASE,
        data={"active": {"id": KEY, "records": records}},
        _remote=lambda: "c" * 40,
    )

    def delayed(*args):
        raise watch.PendingScan()

    monkeypatch.setattr(watch.listing, "prepare", delayed)
    for lookup in (pulls, lambda url: []):
        with pytest.raises(Hold, match="moved"):
            watch.observe(ledger, DOC, lookup)
    ledger._remote = lambda: BASE
    records["listing"] = {"feed": {"updated": 42}}
    for lookup in (pulls, lambda url: []):
        with pytest.raises(Hold, match="changed"):
            watch.observe(ledger, DOC, lookup)


def test_public_summary_redacts_untrusted_errors(tmp_path, monkeypatch):
    app = SimpleNamespace(name=APP)
    summary = tmp_path / "summary"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("FLEET_ACTIVE_POLICY", watch.transaction(DOC))
    monkeypatch.setattr(watch, "policy", lambda: DOC)
    monkeypatch.setattr(
        watch, "load_manifest", lambda _: SimpleNamespace(repo=lambda key: app)
    )
    monkeypatch.setattr(watch, "Ledger", lambda repo: repo)
    monkeypatch.setattr(watch, "APPS", [APP])
    monkeypatch.setattr(watch.sys, "argv", ["observer"])

    def observe(*args):
        raise Hold("untrusted-data: secret")

    monkeypatch.setattr(watch, "observe", observe)
    with pytest.raises(Hold, match="unresolved"):
        watch.main()
    body = summary.read_text()
    assert (
        "Hold (Hold)" in body and "untrusted-data" not in body and "secret" not in body
    )
