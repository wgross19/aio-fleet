"""Offline CLI and release observation, using only a fictitious package."""

import json
import socket
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from aio_fleet import factory as desk
from aio_fleet import public_release, release_dispatch
from aio_fleet import release_feed as feed
from aio_fleet.cli import main
from aio_fleet.manifest import RepoConfig
from aio_fleet.qualification_run import Target

FIXTURE = Path(__file__).parent / "fixtures/factory"
APP = "parcel-aio"
VERSION = "v1.2.4-aio.1"
CPU = "linux/amd64"
DIGEST = "sha256:8d651783016aa84c2196293f1542a15333be38ff4219f674fff6e99f0152bea8"
DOC = {"channels": {APP: {"route": "sealed"}}}
NOW = datetime(2026, 1, 4, tzinfo=UTC)
TARGET = Target(APP, "1" * 64, "2" * 40, "3" * 40, "a" * 40)
CHECK = [
    "factory",
    "check",
    str(FIXTURE / "index.json"),
    str(FIXTURE / "receipts.json"),
    "--source",
    TARGET.source,
    "--repo",
    f"example/{APP}",
    "--version",
    VERSION,
    "--digest",
    DIGEST,
    "--platform",
    CPU,
    "--require",
    "search",
]


@pytest.fixture(autouse=True)
def isolation(monkeypatch):
    def deny(*args, **kw):
        pytest.fail("Network, subprocess or dispatch in offline test")

    for module, name in [
        (socket, "create_connection"),
        (socket, "getaddrinfo"),
        (socket, "socket"),
        (subprocess, "Popen"),
        (desk.jobs, "dispatch"),
        (desk.release_sequence, "protected_step"),
    ]:
        monkeypatch.setattr(module, name, deny)


def test_offline_check_is_standalone_and_not_enrollment(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(CHECK) == 0
    out = capsys.readouterr().out
    assert DIGEST in out and "cannot prove" in out
    assert not list(tmp_path.iterdir())
    assert APP not in public_release.APP_TESTS and APP not in desk.APPS
    with pytest.raises(SystemExit):
        main(CHECK + ["--publish"])


@pytest.mark.parametrize(
    "fault",
    [
        "source",
        "repo",
        "platform",
        "version",
        "digest",
        "valid",
        "missing",
        "extra",
        "downgrade",
        "failed",
        "skipped",
        "omitted",
        "duplicate",
        "malformed",
        "index",
        "symlink",
        "extra_cpu",
        "no_receipt",
    ],
)
def test_bad_evidence(tmp_path, capsys, fault):
    data = json.loads(Path(CHECK[3]).read_bytes())
    row = data[CPU]
    args = CHECK.copy()
    if fault in row:
        row[fault] = "changed"
    if fault == "missing":
        del row["tests"]["search"]
    if fault == "omitted":
        del row["tests"]["image_identity"]
    if fault == "extra":
        row["tests"]["untrusted"] = "failed"
    if fault == "downgrade":
        del row["tests"]["interrupted_migration"]
    if fault == "failed":
        row["tests"]["restore"] = "failed"
    if fault == "skipped":
        row["tests"]["restart"] = "skipped"
    if fault == "extra_cpu":
        args += ["--platform", "linux/arm64"]
    if fault == "no_receipt":
        data.clear()
    path = tmp_path / "test.json"
    path.write_text(json.dumps(data))
    args[3] = str(path)
    if fault == "index":
        path.write_bytes(Path(args[2]).read_bytes() + b" ")
        args[2], args[3] = str(path), CHECK[3]
    if fault == "malformed":
        path.write_text("sensitive text")
    if fault == "duplicate":
        path.write_text(
            json.dumps(data).replace('"valid": true', '"valid": false, "valid": true')
        )
    if fault == "symlink":
        link = tmp_path / "link"
        link.symlink_to(path)
        args[3] = str(link)
    assert main(args) == 1
    out = capsys.readouterr().out
    assert "Hold" in out and "sensitive text" not in out


def ledger(*names):
    repo = RepoConfig(APP, {"image_name": "example/" + APP}, {}, "example")
    active = {
        "records": {k: {"fixture": True} for k in names},
        "id": TARGET.key,
        "claim": {"version": VERSION},
        "image": None,
        "verified": [],
    }
    return SimpleNamespace(
        repo=repo,
        data={"floor": "v1.2.3-aio.1", "active": active},
        head=TARGET.ledger,
        _remote=lambda: TARGET.ledger,
    )


def test_review_and_scope(tmp_path, monkeypatch):
    monkeypatch.setattr(desk, "APPS", (APP,))
    monkeypatch.setattr(
        desk,
        "load_manifest",
        lambda path: SimpleNamespace(repo=lambda app: ledger().repo),
    )
    monkeypatch.setattr(desk, "Ledger", lambda repo: ledger())
    monkeypatch.setattr(desk, "policy", lambda: DOC)
    base = desk.preview.release_checks([], ["src/runtime.py"], extra=("search",))
    extensive = desk.preview.release_checks(
        [], ["src/new-unknown.file"], extra=("search",)
    )
    assert (
        base["checks"] == extensive["checks"]
        and "independent restore" in base["checks"]
    )
    assert set(extensive["extended"]) == set(desk.preview.RISK)
    assert set(desk.preview.release_checks([], ["db/schema.sql"])["extended"]) == {
        "migration"
    }
    result = {
        "plan": {"app": APP, "base": "4" * 40, "version": VERSION},
        "local_controller": {"base": TARGET.fleet, "dirty": False},
        "fleet": TARGET.fleet,
        "upstream": "5" * 40,
        "paths_examined": 1,
        "policy": "6" * 64,
        "ledger": TARGET.ledger,
        "review_pin": "7" * 64,
        "previous": ["v1.2.3-aio.1"],
        "coverage": extensive,
    }
    before = {"Dockerfile": b"old\n", "README.md": b"old\n"}
    monkeypatch.setattr(
        desk.preview,
        "inspect",
        lambda *args: (result, before, dict.fromkeys(before, b"new\n")),
    )
    folder = tmp_path / "review"
    assert main(["factory", "preview", APP, VERSION, str(folder)]) == 0
    assert "ambiguous" in (folder / "review.md").read_text()
    assert b"Dockerfile" in (folder / "source.patch").read_bytes()
    assert b"README.md" in (folder / "release.patch").read_bytes()
    assert main(["factory", "preview", APP, VERSION, str(folder)]) == 1


def test_collect_read_only_and_repeatable(tmp_path, monkeypatch):
    folder = tmp_path / "evidence"
    monkeypatch.setattr(desk, "APPS", (APP,))
    monkeypatch.setattr(desk.jobs, "current", lambda *args: TARGET)
    monkeypatch.setattr(desk.jobs, "guard", lambda t: None)
    report = {
        "kind": "native-review-only",
        "index": DIGEST,
        "platforms": {CPU: "sha256:" + "3" * 64},
    }
    seen = []

    def step(target, root, *, execute=False):
        assert not execute and root == folder and target == TARGET
        seen.append(target)
        return (101, report) if len(seen) > 1 else (None, None)

    monkeypatch.setattr(desk.jobs, "step", step)
    args = ["factory", "collect", APP, TARGET.key, str(folder)]
    with pytest.raises(SystemExit):
        main(args + ["--dispatch", TARGET.fleet])
    assert main(args) == 2 and not list(folder.iterdir())
    assert main(args) == main(args) == 0
    raw = folder / (APP + "-101.json")
    review = raw.with_suffix(".md")
    assert desk.digest(raw.read_bytes()) in review.read_text()
    raw.write_bytes(b"different")
    assert main(args) == 1 and raw.read_bytes() == b"different"


def test_status_fences_and_holes():
    current = ledger()

    def read():
        return desk.status(current, DOC, now=NOW, checkpoint=lambda: None)

    assert read()["stage"] == "reserved"
    rec = current.data["active"]["records"]
    rec["source"] = {"ok": 1}
    assert "Collect" in read()["next"]
    rec["evidence"] = {"ok": 1}
    with pytest.raises(desk.Hold):
        read()
    rec["build"] = {"ok": 1}
    assert read()["stage"] == "hold" and "Never rebuild" in read()["next"]
    current.data["writer"] = {"run": 21}
    assert "Writer" in read()["next"]
    current.data.update(active=None, writer=None)
    assert read()["stage"] == "idle"
    current._remote = lambda: "7" * 40
    with pytest.raises(desk.Hold, match="moved"):
        read()


def catalog():
    docker = "example/" + APP
    icon = "icons/parcel.png"
    xml = APP + ".xml"
    fields = dict.fromkeys(feed.FIELDS, "test")
    fields.update(
        Name=APP,
        Repository=docker,
        TemplateURL="https://" + feed.RAW + feed.PREFIX + xml,
        Icon="https://" + feed.RAW + feed.PREFIX + icon,
        Privileged="false",
    )
    body = "".join(f"<{k}>{v}</{k}>" for k, v in fields.items())
    text = (
        "<Container>"
        + body
        + '<Changes>Update</Changes><Category>Tools:Utilities</Category><Config Type="Port" Target="8000">8000</Config></Container>'
    )
    assets = {xml: text.encode(), icon: b"\x89PNG\r\n\x1a\nfixture"}
    fields.update(
        CategoryList=["Tools-Utilities"],
        ChangeLogPresent="1",
        Config=[{"@attributes": {"Type": "Port", "Target": "8000"}, "value": "8000"}],
    )
    return (
        docker,
        icon,
        assets,
        {"last_updated_timestamp": int(NOW.timestamp()) - 1, "applist": [fields]},
    )


def test_pending_delivery_and_reconciled_finish(monkeypatch):
    current = ledger(
        "source", "build", "evidence", "distribution", "smoke", "github_release"
    )
    docker, icon, assets, primary = catalog()
    monkeypatch.setattr(release_dispatch, "APPS", (APP,))
    monkeypatch.setattr(desk.release_watch, "merged_number", lambda *args: 12)

    def proof(obj, doc, req):
        assert req.op == "finish" and obj == current
        result = feed.compare_listing(
            APP, docker, icon, assets, primary, NOW.isoformat(), NOW.timestamp()
        )
        return {"feed": result, "catalog": {"number": 12}}

    monkeypatch.setattr(desk.release_listing, "prepare", proof)

    def observe():
        return desk.status(
            current, DOC, now=NOW, checkpoint=lambda: NOW - timedelta(hours=3)
        )

    before = desk.transaction(current.data)
    assert "Awaiting" in observe()["next"] and "warning" in observe()
    primary["last_updated_timestamp"] += 1
    assert "Review finish" in observe()["next"]
    assert desk.transaction(current.data) == before
    primary["applist"][0]["Config"][0]["value"] = "other"
    with pytest.raises(desk.Hold, match="settings"):
        observe()


def test_patch_lost_reply_and_revocation(monkeypatch):
    """Drive the real transfer loop. Only this test process recognizes the fixture."""
    from aio_fleet import promotion
    from aio_fleet.checks import check_external_id

    repo = RepoConfig(
        APP,
        {"public": True, "catalog_published": True, "image_name": "example/" + APP},
        {},
        "example",
    )

    def reviewed(base, head, merged, job):
        return {
            "base": base,
            "sha": head,
            "checked_sha": head,
            "verified_bot": True,
            "allowed_diff": True,
            "current_base": True,
            "issuer": 4643060,
            "status": "success",
            "merged_sha": merged,
            "merged_check_sha": merged,
            "merged_status": "success",
            "merged_tree": "d" * 40,
            "merged_check_id": job,
            "merged_issuer": 4643060,
            "merged_external_id": check_external_id(repo, sha=merged, event="push"),
        }

    receipt = json.loads((FIXTURE / "receipts.json").read_bytes())
    state = dict.fromkeys(
        (
            "stable",
            "trusted_source",
            "release_notes",
            "xml_help",
            "documentation",
            "saved_settings_compatible",
            "catalog_preflight",
            "source_chain_verified",
        ),
        True,
    )
    state.update(
        version=VERSION,
        upstream_sha="e" * 40,
        main_sha=TARGET.source,
        merged_check_sha=TARGET.source,
        source_pr=reviewed("1" * 40, "2" * 40, "3" * 40, 11),
        release_pr=reviewed("3" * 40, "4" * 40, TARGET.source, 12),
        candidate={CPU: receipt[CPU]["digest"]},
        receipts=receipt,
    )
    assert public_release.decide(repo, state).action == "exclude"
    monkeypatch.setitem(
        public_release.APP_TESTS, APP, public_release.STATEFUL | {"search"}
    )
    first = "one.invalid/parcel"
    second = "two.invalid/parcel"
    source = "fixture.invalid/parcel@" + DIGEST
    prior = b"prior"
    targets = [
        promotion.Target(name, host, desk.digest(prior))
        for name, host in [("dockerhub", first), ("ghcr", second)]
    ]
    store = {
        source: (FIXTURE / "index.json").read_bytes(),
        first + ":latest": prior,
        second + ":latest": prior,
    }
    writes = []
    confirmed = set()

    class Registry:
        rehearsal = True

        def read(self, ref):
            return store.get(ref)

        def copy(self, src, dest):
            assert src == source
            store[dest] = store[src]
            writes.append(dest)
            if len(writes) == 7:
                raise TimeoutError("lost reply")

    allowed = False

    def attempt():
        return promotion.reconcile(
            repo,
            state,
            source,
            DIGEST,
            targets,
            Registry(),
            lambda: allowed,
            lambda *args: confirmed.add(args),
            full_tags=True,
        )

    with pytest.raises(desk.Hold):
        attempt()
    assert not writes
    allowed = True
    receipt[CPU]["tests"]["restore"] = "failed"
    with pytest.raises(desk.Hold, match="incomplete"):
        attempt()
    assert not writes
    receipt[CPU]["tests"]["restore"] = "passed"
    with pytest.raises(TimeoutError):
        attempt()
    assert len(writes) == 7 and len(confirmed) == 6
    allowed = False
    with pytest.raises(desk.Hold):
        attempt()
    assert len(writes) == 7
    allowed = True
    state.update(attempt())
    assert attempt() == {"dockerhub": state["candidate"], "ghcr": state["candidate"]}
    assert len(writes) == len(set(writes)) == len(confirmed) == 8
    state.update(
        stable_tags=attempt(),
        published_smoke="verified",
        github_release="verified",
        catalog_merge="verified",
        ca_feed="pending",
    )
    assert public_release.decide(repo, state).action == "wait"
    state["ca_feed"] = "verified"
    assert public_release.decide(repo, state).notification == "passed"


@pytest.mark.parametrize("fault", ["none", "interruption", "data_loss", "settings"])
def test_migration_against_a_restored_copy(tmp_path, fault):
    """Example product-side test. The platform reads only the resulting status."""
    import sqlite3
    from contextlib import closing

    original = tmp_path / "old.db"
    copy = tmp_path / "trial.db"
    restore = tmp_path / "restored.db"
    with closing(sqlite3.connect(original)) as db:
        db.executescript("""
          CREATE TABLE docs(id integer primary key, value text);
          INSERT INTO docs VALUES(1,'first'),(2,'second');
          CREATE TABLE settings(k text primary key,v text);
          INSERT INTO settings VALUES('mount','/persist'),('key','fixture-only');
          PRAGMA user_version=1;
        """)
        for path in [copy, restore]:
            with closing(sqlite3.connect(path)) as output:
                db.backup(output)

    def inventory(path):
        with closing(sqlite3.connect(path)) as conn:
            assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            return (
                conn.execute("select id,value from docs order by id").fetchall(),
                conn.execute("select * from settings order by k").fetchall(),
                conn.execute("pragma user_version").fetchone()[0],
            )

    baseline = inventory(original)
    assert inventory(restore) == baseline

    def upgrade(interrupt):
        with closing(sqlite3.connect(copy)) as conn, conn:
            conn.execute("BEGIN")
            conn.execute("alter table docs add column label text")
            if interrupt:
                raise InterruptedError
            if fault == "data_loss":
                conn.execute("delete from docs where id=2")
            if fault == "settings":
                conn.execute("update settings set v='replaced'")
            conn.execute("pragma user_version=2")

    if fault == "interruption":
        with pytest.raises(InterruptedError):
            upgrade(True)
        assert inventory(copy) == baseline
    upgrade(False)
    docs, settings, schema = inventory(copy)
    assert schema == 2 and inventory(restore) == inventory(original) == baseline
    # A newer schema is insufficient. Compare application rows and user settings.
    rows = json.loads(Path(CHECK[3]).read_bytes())
    checks = rows[CPU]["tests"]
    checks["read_previous"] = "passed" if docs == baseline[0] else "failed"
    checks["credentials"] = "passed" if settings == baseline[1] else "failed"
    path = tmp_path / "receipts.json"
    path.write_text(json.dumps(rows))
    args = CHECK.copy()
    args[3] = str(path)
    assert main(args) == int(fault in ("data_loss", "settings"))


def test_two_platforms_and_one_substituted_digest(tmp_path):
    index = json.loads(Path(CHECK[2]).read_bytes())
    receipts = json.loads(Path(CHECK[3]).read_bytes())
    other = "linux/arm64"
    second = desk.digest(b"synthetic arm64")
    index["manifests"].append(
        {
            **index["manifests"][0],
            "digest": second,
            "platform": {"os": "linux", "architecture": "arm64"},
        }
    )
    receipts[other] = {**receipts[CPU], "digest": second, "platform": other}
    raw = json.dumps(index).encode()
    a, b = tmp_path / "index", tmp_path / "receipts"
    a.write_bytes(raw)
    b.write_text(json.dumps(receipts))
    args = CHECK + ["--platform", other]
    args[2:4] = [str(a), str(b)]
    args[args.index(DIGEST)] = desk.digest(raw)
    assert main(args) == 0
    receipts[other]["digest"] = receipts[CPU]["digest"]
    b.write_text(json.dumps(receipts))
    assert main(args) == 1


def test_status_json_and_redaction(monkeypatch, capsys):
    current = ledger("source")
    monkeypatch.setattr(desk, "APPS", (APP,))
    monkeypatch.setattr(
        desk,
        "load_manifest",
        lambda path: SimpleNamespace(repo=lambda app: current.repo),
    )
    monkeypatch.setattr(desk, "Ledger", lambda repo: current)
    monkeypatch.setattr(desk, "policy", lambda: DOC)
    args = ["factory", "status", APP, "--json"]
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["stage"] == "source"
    current.data["writer"] = {"run": 4}
    assert main(args) == 1
    assert json.loads(capsys.readouterr().out)["stage"] == "hold"

    def unavailable():
        raise RuntimeError("private response")

    current._remote = unavailable
    assert main(args) == 1
    result = capsys.readouterr().out
    assert "private response" not in result and json.loads(result)["stage"] == "hold"


def test_scheduler_uses_successful_main_runs_only():
    def run(at, event="schedule", branch="main", result="success"):
        return {
            "event": event,
            "head_branch": branch,
            "conclusion": result,
            "created_at": at.isoformat(),
        }

    old = NOW - timedelta(hours=6)
    rows = [
        run(NOW, "workflow_dispatch"),
        run(NOW, branch="other"),
        run(NOW, result="failure"),
        run(old),
    ]
    assert desk.last_checkpoint(lambda _: {"workflow_runs": rows}) == old
    assert desk.last_checkpoint(lambda _: {"workflow_runs": []}) is None


def test_no_publisher_in_factory_parser():
    from aio_fleet.cli import build_parser

    parser = build_parser()
    for write in (
        "publish",
        "promote",
        "approve",
        "reserve",
        "finish",
        "rollback",
        "dispatch",
    ):
        with pytest.raises(SystemExit):
            parser.parse_args(["factory", write])


def test_reject_a_duplicate_candidate_run(monkeypatch):
    monkeypatch.setattr(desk.jobs, "APPS", (APP,))
    target = TARGET
    workflow, title, _ = target.job("build")
    hosted = desk.jobs.hosted
    row = {
        "id": 101,
        "display_title": title,
        "path": workflow,
        "event": "workflow_dispatch",
        "head_sha": target.fleet,
        "head_branch": "main",
        "run_attempt": 1,
        "actor": {"id": hosted.OWNER},
        "triggering_actor": {"id": hosted.OWNER},
        "repository": {"id": hosted.FLEET_ID},
        "head_repository": {"id": hosted.FLEET_ID},
        "status": "completed",
        "conclusion": "success",
    }
    assert desk.jobs.locate([row], target, "build") == ("complete", 101)
    with pytest.raises(desk.Hold):
        desk.jobs.locate([row, {**row, "id": 102}], target, "build")


def test_owner_decision_binds_one_plan_and_first_attempt(monkeypatch):
    """Supply GitHub-shaped data in memory. A digest alone carries no authority."""
    seq = desk.release_sequence
    owner = {"login": seq.REPOSITORY.split("/")[0], "id": seq.guard.OWNER}
    repo = {"full_name": seq.REPOSITORY, "id": seq.guard.FLEET_ID}
    env = {"name": "registry-publish", "id": seq.guard.REGISTRY}
    plan = {
        "run": 42,
        "app": APP,
        "fleet": TARGET.fleet,
        "reservation": TARGET.key,
        "index": DIGEST,
        "window": seq.deadlines(NOW.isoformat(), NOW.isoformat()),
        "effects": list(seq.EFFECTS),
    }
    root = seq.chain.github(seq.REPOSITORY)
    run = root + "/actions/runs/42"
    approval = {
        "user": owner,
        "state": "approved",
        "comment": "approve " + seq.transaction(plan),
        "environments": [env],
    }
    data = {
        run: {
            "id": 42,
            "head_sha": TARGET.fleet,
            "path": seq.WORKFLOW,
            "workflow_id": 12,
            "head_branch": "main",
            "event": "workflow_dispatch",
            "run_attempt": 1,
            "repository": repo,
            "head_repository": repo,
            "actor": owner,
            "triggering_actor": owner,
            "created_at": NOW.isoformat(),
            "display_title": f"promote / {APP} / {TARGET.key}",
            "status": "in_progress",
            "conclusion": None,
        },
        root + "/actions/workflows/" + Path(seq.WORKFLOW).name: {
            "id": 12,
            "path": seq.WORKFLOW,
            "state": "active",
        },
        root + "/environments/registry-publish": {
            **env,
            "can_admins_bypass": False,
            "deployment_branch_policy": {
                "protected_branches": True,
                "custom_branch_policies": False,
            },
            "protection_rules": [
                {
                    "type": "required_reviewers",
                    "prevent_self_review": False,
                    "reviewers": [{"type": "User", "reviewer": owner}],
                }
            ],
        },
        run + "/approvals": [approval],
    }
    monkeypatch.setattr(seq.publish, "current_time", lambda: NOW)
    read = data.__getitem__
    seq.decision(plan, read)
    for changed in ({"index": desk.digest(b"swapped")}, {"effects": ["promote"]}):
        with pytest.raises(desk.Hold):
            seq.decision({**plan, **changed}, read)
    for reviews in (
        [],
        [approval, approval],
        [{**approval, "state": "rejected"}],
        [{**approval, "user": {**owner, "id": 7}}],
        [{**approval, "environments": [{**env, "id": 8}]}],
    ):
        data[run + "/approvals"] = reviews
        with pytest.raises(desk.Hold):
            seq.decision(plan, read)
    data[run + "/approvals"] = [approval]
    data[run]["run_attempt"] = 2
    with pytest.raises(desk.Hold):
        seq.decision(plan, read)
    data[run]["run_attempt"] = 1
    monkeypatch.setattr(
        seq.publish,
        "current_time",
        lambda: seq.instant(plan["window"]["resume_before"]),
    )
    with pytest.raises(desk.Hold):
        seq.decision(plan, read)
