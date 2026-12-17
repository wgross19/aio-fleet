import json
import shutil
import subprocess
import zipfile
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_archive_audit import make_pair
from test_field_evidence import NOW, filled, setup
from test_hosted_receipts import APP, SHA, actions
from test_locked_archive import bundle
from test_release_build import metrics
from test_release_chain import BASE, sample
from test_release_gate import settings
from test_release_owner import remote
from test_sealed_transfer import PLATFORM

from aio_fleet import archive_audit
from aio_fleet import hosted_receipts as hosted
from aio_fleet import production_publish as publish
from aio_fleet import registry_transport as transport
from aio_fleet import release_controller as control
from aio_fleet import release_dispatch as dispatch
from aio_fleet import release_gate as gate
from aio_fleet.evidence_store import EvidenceStore
from aio_fleet.journal import git, transaction
from aio_fleet.promotion import Hold, immutable_tags
from aio_fleet.release_ledger import Ledger
from aio_fleet.release_owner import own


def claim(source):
    _, entry, _ = sample()
    plan = entry["plan"]
    plan["previous"] = source["versions"]
    selected = plan["candidate"]
    return {
        "plan_id": transaction(plan),
        "plan": plan,
        "slot": selected["slot"],
        "version": source["state"]["version"],
        "upstream_sha": selected["upstream_sha"],
        "closed": entry["closed"],
        "origin": transaction({k: v for k, v in source.items() if k != "state"}),
    }


def example(tmp_path, monkeypatch):
    raw, repo, key, envelope, prior_proof, _ = bundle(tmp_path)
    store = EvidenceStore(tmp_path / "assembled")
    _, source, _ = setup(APP)
    source_sha = source["state"]["main_sha"]
    version = source["state"]["version"]
    with raw.open(*envelope) as f:
        source["previous"] = json.load(f)["previous"]
    tag = "v1.1.1-aio.1"
    prior = source["previous"]["dockerhub"]
    source["indexes"] = {
        "latest": prior,
        tag: prior,
        "v1.1.0-aio.1": "sha256:" + "7" * 64,
    }
    with raw.open(*prior_proof) as f:
        source["history"][tag][PLATFORM] = json.load(f)["attestation"]["document"][
            "platforms"
        ][PLATFORM]["upgrades"][tag]["from"]
    source.update(
        app=APP,
        closed="2026-12-11",
        floor=tag,
        versions=list(source["history"]),
        base=BASE,
    )
    key = transaction(claim(source))
    monkeypatch.setitem(
        archive_audit.FIXTURES, APP, (source_sha, *archive_audit.FIXTURES[APP][1:])
    )
    pair = make_pair(
        tmp_path,
        None,
        APP,
        "amd64",
        labels={
            "org.opencontainers.image.revision": source_sha,
            "org.opencontainers.image.version": version,
        },
    )
    with zipfile.ZipFile(pair["observation"]) as f:
        facts = json.loads(f.read("candidate.json"))
    with zipfile.ZipFile(pair["observation"], "w") as out:
        out.writestr(
            "native.json",
            json.dumps(
                {
                    "reservation": key,
                    "version": version,
                    "facts": facts,
                    "workload": metrics(APP, facts["config"]),
                }
            ),
        )
    jobs, artifacts, records = actions()
    observed = hosted.observe(
        42, hosted.WORKFLOW, SHA, jobs, artifacts, records.__getitem__
    )
    for name, row in observed["artifacts"].items():
        path = pair["build" if name.startswith("candidate-") else "observation"]
        row.update(digest=hosted.digest(path.read_bytes()), size=path.stat().st_size)
        with path.open("rb") as f:
            store.ingest(f, row["digest"], row["size"])
    monkeypatch.setattr(publish.field, "observe", lambda *args: deepcopy(observed))
    build, _ = publish.field.inspect_run(store, repo, source, key, 42, SHA)

    def read(ref):
        pin = prior if ref in ("latest", tag) else ref
        return (raw.root / "objects" / pin[7:]).read_bytes()

    def verify(key, size, *, retain=None):
        with raw.open(key, size) as stream:
            if retain is not None:
                retain.ingest(stream, key, size)

    def clients(app, access, guard):
        assert (
            app == repo.name
            and isinstance(access, publish.origin.Anonymous)
            and not guard()
        )
        return [SimpleNamespace(read=read, verify_object=verify) for _ in range(2)]

    monkeypatch.setattr(publish.previous_image, "endpoints", clients)

    monkeypatch.setattr(publish, "current_time", lambda: NOW)
    return store, repo, key, filled(repo, source, build), source


def test_recover_actions_after_lost_first_claim(tmp_path, monkeypatch):
    """Recreate the inventory from the original ZIPs after a crash during claim."""
    store, repo, key, report, source = example(tmp_path, monkeypatch)
    policy = settings()
    initial = {k: v for k, v in source.items() if k not in {"state", "base"}}
    origin = {**initial, "base": source["base"]}
    policy["channels"][APP]["activation"] = transaction(initial)
    gate.enrolled(APP, policy)
    subprocess.run(["git", "init", "--bare", str(tmp_path / "remote")], check=True)
    checkout = tmp_path / "work"
    (checkout / "tests/fixtures").mkdir(parents=True)
    shutil.copy("tests/fixtures/catalog-history.yml", checkout / "tests/fixtures")
    monkeypatch.chdir(checkout)
    git("init")
    git("remote", "add", "origin", str(tmp_path / "remote"))
    ledger = Ledger(repo)
    ledger.seed(initial["floor"], initial["closed"], initial=initial)
    reservation = claim(source)
    entry = {
        "id": reservation["plan_id"],
        "plan": reservation["plan"],
        "closed": reservation["closed"],
    }
    with own(ledger, run=11, attempt=1, fleet=SHA, authorized=lambda: True) as owner:
        assert owner.reserve(entry, reservation["version"], origin=origin) == key
        owner.bind(key, "source", source)

    def download(target, row):
        with store.open(row["digest"], row["size"]) as stream:
            return target.ingest(stream, row["digest"], row["size"])

    # Only the Actions network read is replaced. Exercise the real ZIP parser.
    original = hosted.collect
    monkeypatch.setattr(
        publish.field, "collect", lambda *a: original(*a, fetch=download)
    )
    monkeypatch.setattr(control, "gate", lambda *a, **kw: (policy, SHA, run))
    monkeypatch.setattr(control, "http_json", lambda url: remote(id=41, head_sha=SHA))
    monkeypatch.setattr(
        control.chain,
        "tip",
        lambda name: SHA if name == control.REPOSITORY else source["state"]["main_sha"],
    )
    monkeypatch.setattr(publish, "grants", lambda repo: SimpleNamespace(app=repo.name))
    monkeypatch.setattr(publish, "refresh", lambda *_: source)
    run = 41
    req = dispatch.Request(APP, "promote", key, "", None, None, report)
    expected = dispatch.preflight(ledger, policy, SHA, req)

    def runner(ledger):
        target = EvidenceStore(tmp_path / str(run))
        row = publish.receipt(target, ledger, policy, SHA, key, report)
        assert transaction(row) == expected
        return target

    def lost_ack(data):
        Ledger._save(ledger, data)
        raise TimeoutError

    monkeypatch.setattr(ledger, "_save", lost_ack)
    with pytest.raises(TimeoutError):
        publish.publish(
            ledger, policy, SHA, run, key, report, "", expected, runner(ledger)
        )
    stopped = Ledger(repo)
    assert stopped.data["writer"]["run"] == run
    records = stopped.data["active"]["records"]
    assert set(records) == {"source", "build"}

    row = records["build"]["custody"]
    assert row["report"] == transaction(report) and row["build"] == 42
    assert "signed" not in row
    run = 43
    recovered = runner(stopped)
    previous = source["indexes"]["latest"]
    with recovered.open(
        previous,
        dict(publish.release_bundle.document(recovered, row["inventory"])["objects"])[
            previous
        ],
    ) as stream:
        baseline = stream.read()
    destinations = {}

    class Registry:
        def __init__(self, host, path, grants, guard):
            assert host in transport.HOSTS and grants.app == APP
            self.guard = guard
            self.objects = destinations[host] = {"latest": baseline}

        def read(self, tag):
            return self.objects.get(tag)

        def put_blob(self, path):
            self.objects[path.name] = path.read_bytes()

        def verify_blob(self, path):
            assert self.objects[path.name] == path.read_bytes()

        def put_manifest(self, tag, body, media):
            assert self.guard()
            self.objects[tag] = self.objects[transport.digest(body)] = body

    monkeypatch.setattr(transport, "Endpoint", Registry)
    assert row["index"] in publish.publish(
        stopped, policy, SHA, run, key, report, stopped.head, expected, recovered
    )
    final = Ledger(repo).data
    assert not final["writer"]
    assert final["active"]["records"]["evidence"] == records["build"]["custody"]
    assert len(final["active"]["verified"]) == 8
    assert set(destinations) == set(transport.HOSTS)
    for objects in destinations.values():
        for tag in (*immutable_tags(source["state"]), "latest"):
            assert transport.digest(objects[tag]) == row["index"]


def test_storage_contract_and_retired_workflows():
    from pathlib import Path

    import yaml

    from aio_fleet.release_build import WORKFLOW, policy

    settings = policy()["storage"]
    assert settings == {
        "staging": "github-actions",
        "retention_days": 7,
        "backup": "seaweedfs",
        "releases_per_app": 3,
    }
    jobs = yaml.safe_load(Path(WORKFLOW).read_text())["jobs"]
    uploads = [
        s["with"]
        for job in jobs.values()
        for s in job["steps"]
        if s.get("uses", "").startswith("actions/upload-artifact@")
    ]
    assert len(uploads) == 2
    for step in uploads:
        assert step["retention-days"] == settings["retention_days"]
        assert step["if-no-files-found"] == "error"
        assert not step.get("overwrite", False)
    for name in ("nas-receipt", "archive-release", "archive-drill"):
        assert not Path(".github/workflows", name + ".yml").exists()
    assert not Path("infra/unraid/Worker.Dockerfile").exists()


@pytest.mark.parametrize(
    "change",
    [
        {"archive": None},
        {"attestor": None},
        {"storage": {}},
        {"storage": {**settings()["storage"], "releases_per_app": 4}},
        {"storage": {**settings()["storage"], "retention_days": 7.0}},
    ],
)
def test_no_fallback_to_other_storage(change):
    with pytest.raises(Hold):
        gate.enrolled(APP, {**settings(), **change})


@pytest.mark.parametrize(
    "fault",
    ["stale", "empty", "upgrade", "extra", "source", "trial", "receipt", "stateful"],
)
def test_review_cannot_replace_measurements(fault, monkeypatch):
    repo, source, proof = setup("honcho-aio")
    report = filled(repo, source, proof)
    monkeypatch.setattr(publish, "current_time", lambda: NOW)
    state = publish.reviewed_state(repo, source, proof, report, recovering=False)
    assert all(
        r["review"] == "registry-publish" and "attestor" not in r
        for r in state["receipts"].values()
    )
    first = next(iter(report["platforms"].values()))
    if fault == "stale":
        from datetime import timedelta

        monkeypatch.setattr(publish, "current_time", lambda: NOW + timedelta(hours=73))
    elif fault == "empty":
        report["measured_at"] = None
    elif fault == "upgrade":
        next(iter(first["upgrades"].values()))["rollback"] = "skipped"
    elif fault == "extra":
        report["signature"] = "unused"
    elif fault == "source":
        report["source"] = "0" * 40
    elif fault == "trial":
        proof["reservation"] = "trial"
    elif fault == "receipt":
        first["workload"]["receipt"] = None
    else:
        first["stateful"]["verified_data"] = "skipped"
    with pytest.raises(Hold):
        publish.reviewed_state(repo, source, proof, report, recovering=False)
