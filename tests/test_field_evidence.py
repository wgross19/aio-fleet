import json
import runpy
import subprocess
from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest
from test_locked_archive import Service, bundle
from test_public_release import complete

from aio_fleet import field_evidence as field
from aio_fleet import locked_archive as archive
from aio_fleet.evidence_store import EvidenceStore, _canonical
from aio_fleet.promotion import Hold

NOW = datetime(2026, 12, 16, 6, tzinfo=UTC)
DIGEST = "sha256:" + "9" * 64


def generate(tmp):
    key = tmp / "test"
    subprocess.run(
        ["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
        check=True,
    )
    public = " ".join((tmp / "test.pub").read_text().split()[:2])

    def sign(doc, namespace=field.NAMESPACE):
        result = subprocess.run(
            ["/usr/bin/ssh-keygen", "-Y", "sign", "-n", namespace, "-f", str(key), "-"],
            input=_canonical(doc),
            check=True,
            capture_output=True,
        )
        return {"document": doc, "signature": result.stdout.decode()}

    return public, sign


@pytest.fixture(scope="module")
def keys(tmp_path_factory):
    return generate(tmp_path_factory.mktemp("disposable"))


def setup(app, *, dual=False):
    repo, state = complete(app, dual=dual)
    platforms = state["candidate"]
    for k in (
        "candidate",
        "receipts",
        "dockerhub",
        "ghcr",
        "stable_tags",
        "published_smoke",
        "github_release",
        "catalog_merge",
        "ca_feed",
    ):
        state.pop(k)
    origin = {
        "state": state,
        "previous": {"ghcr": DIGEST, "dockerhub": DIGEST},
        "history": {
            "v1.1.1-aio.1": dict.fromkeys(platforms, DIGEST),
            "v1.1.0-aio.1": dict.fromkeys(platforms, "sha256:" + "7" * 64),
        },
    }
    proof = {
        "repo": repo.github_repo,
        "index": DIGEST,
        "reservation": "1" * 64,
        "version": state["version"],
        "source": state["main_sha"],
        "build_run": "42",
        "identity": {
            "id": 42,
            "path": field.WORKFLOW,
            "completed": (NOW - timedelta(hours=1)).isoformat(),
        },
        "platforms": platforms,
    }
    return repo, origin, proof


def filled(repo, source, build):
    doc = field.challenge(repo, source, build)
    doc["measured_at"] = NOW.isoformat()
    host = doc["docker_man"]
    host.update(
        unraid="7.1.0",
        current="passed",
        receipt=DIGEST,
        saved=dict.fromkeys(host["saved"], "passed"),
    )
    for p in doc["platforms"].values():
        for v in p["upgrades"].values():
            v.update(upgrade="passed", rollback="passed", receipt=DIGEST)
        p["workload"].update(
            records=400,
            requests=25,
            errors=0,
            peak_bytes=140000000,
            growth_bytes=12345,
            concurrency=3,
            receipt=DIGEST,
        )
        if "stateful" in p:
            p["stateful"] = dict.fromkeys(p["stateful"], "passed")
            p["stateful"]["receipt"] = DIGEST
    return doc


ARM = "linux/arm64"
AMD = "linux/amd64"
BROKEN = "v3.3.0-aio.1"
WORKING = "v3.3.0-aio.2"


def honcho_history(*, dual=True):
    """Use the native runner's own pins, independently of the form generator."""
    native = runpy.run_path("infra/runtime/honcho-history.py")
    assert native["RECOVERY_SEEDS"]["arm64", BROKEN] == WORKING
    repo, source, build = setup("honcho-aio", dual=dual)
    source["floor"] = WORKING
    source["versions"] = [WORKING, BROKEN]
    source["history"] = {
        tag: {
            "linux/" + arch: "sha256:" + pins[tag]
            for arch, pins in native["IMAGES"].items()
        }
        for tag in source["versions"]
    }
    return repo, source, build


def test_amd_candidate_requires_both_amd_upgrades_and_binds_all_old_platforms():
    repo, source, build = honcho_history(dual=False)
    doc = filled(repo, source, build)
    assert set(doc["platforms"]) == {AMD}
    row = doc["platforms"][AMD]
    assert set(row["upgrades"]) == {BROKEN, WORKING} and "recovery" not in row
    accepted = field.measurements(repo, source, build, doc, NOW, {})
    assert set(accepted["receipts"]) == {AMD}
    extra = deepcopy(doc)
    extra["platforms"][ARM] = row
    with pytest.raises(Hold):
        field.measurements(repo, source, build, extra, NOW, {})
    for tag in (BROKEN, WORKING):
        missing = deepcopy(doc)
        del missing["platforms"][AMD]["upgrades"][tag]
        with pytest.raises(Hold):
            field.measurements(repo, source, build, missing, NOW, {})
    source["history"][WORKING][ARM] = DIGEST
    with pytest.raises(Hold):
        field.measurements(repo, source, build, doc, NOW, {})
    del source["history"][WORKING][ARM]
    with pytest.raises(Hold):
        field.challenge(repo, source, build)


def test_opt_in_never_waives_missing_arm_predecessors():
    repo, source, build = setup("honcho-aio", dual=True)
    for row in source["history"].values():
        del row[ARM]
    with pytest.raises(Hold):
        field.challenge(repo, source, build)


def measured_honcho():
    repo, source, build = honcho_history()
    doc = filled(repo, source, build)
    recovery = doc["platforms"][ARM]["recovery"]
    recovery["failure"].update(
        exit_code=126, reason="exec format error", receipt="sha256:" + "a" * 64
    )
    for role, mark in (("candidate", "b"), ("restore", "c")):
        recovery[role].update(
            read_previous="passed",
            write_new="passed",
            read_after_recreation="passed",
            receipt="sha256:" + mark * 64,
        )
    recovery["restore"]["independent_backup"] = "passed"
    return repo, source, build, doc


def test_known_arm_failure_cannot_be_reported_as_an_upgrade():
    repo, source, build = honcho_history()
    form = field.challenge(repo, source, build)
    amd, arm = (form["platforms"][p] for p in (AMD, ARM))
    assert "recovery" not in amd and set(amd["upgrades"]) == {WORKING, BROKEN}
    assert set(arm["upgrades"]) == {WORKING}
    record = arm["recovery"]
    assert record["failed_tag"] == BROKEN
    assert record["failed_image"] == source["history"][BROKEN][ARM]
    assert record["seed_tag"] == WORKING
    assert record["seed_image"] == source["history"][WORKING][ARM]
    for section in ("failure", "candidate", "restore"):
        assert all(item is None for item in record[section].values())
    legacy = filled(repo, source, build)
    row = legacy["platforms"][ARM]
    del row["recovery"]
    row["upgrades"][BROKEN] = {
        "from": source["history"][BROKEN][ARM],
        "upgrade": "passed",
        "rollback": "passed",
        "receipt": DIGEST,
    }
    with pytest.raises(Hold):
        field.measurements(repo, source, build, legacy, NOW, {})


def test_approved_recovery_is_visible_in_the_qualification(monkeypatch):
    from aio_fleet import production_publish as publish

    repo, source, build, doc = measured_honcho()
    monkeypatch.setattr(publish, "current_time", lambda: NOW)
    result = publish.reviewed_state(repo, source, build, doc, recovering=False)
    assert publish.reviewed_state(repo, source, build, doc, recovering=True) == result
    assert field.decide(repo, result).action == "stage_dockerhub"
    assert result["receipts"][ARM]["recovery"] == doc["platforms"][ARM]["recovery"]
    assert "recovery" not in result["receipts"][AMD]
    assert len(json.dumps(doc).encode()) < 48000


@pytest.mark.parametrize(
    "fault", ["failed", "seed", "moved", "retag", "floor", "order"]
)
def test_no_recovery_for_changed_honcho_history(fault):
    repo, source, build = honcho_history()
    history = source["history"]
    if fault == "failed":
        history[BROKEN][ARM] = DIGEST
    elif fault == "seed":
        history[WORKING][ARM] = DIGEST
    elif fault == "moved":
        history[BROKEN][AMD] = history[BROKEN][ARM]
    elif fault == "retag":
        history["v3.3.0-aio.3"] = history.pop(BROKEN)
    elif fault == "floor":
        source["floor"] = BROKEN
    else:
        source["versions"].reverse()
    with pytest.raises(Hold):
        field.challenge(repo, source, build)


@pytest.mark.parametrize(
    "path,value",
    [
        ("recovery.failed_tag", WORKING),
        ("recovery.seed_tag", BROKEN),
        ("recovery.failed_image", DIGEST),
        ("recovery.seed_image", DIGEST),
        ("recovery.failure.exit_code", 0),
        ("recovery.failure.exit_code", 256),
        ("recovery.failure.exit_code", -1),
        ("recovery.failure.exit_code", True),
        ("recovery.failure.exit_code", "126"),
        ("recovery.failure.reason", "timeout"),
        ("recovery.failure.reason", "passed"),
        ("recovery.failure.receipt", None),
        ("recovery.failure.receipt", DIGEST),
        ("recovery.candidate.read_previous", "skipped"),
        ("recovery.candidate.write_new", None),
        ("recovery.candidate.read_after_recreation", "failed"),
        ("recovery.candidate.receipt", "sha256:" + "a" * 64),
        ("recovery.restore.receipt", "sha256:" + "b" * 64),
        ("recovery.restore.receipt", "abc"),
        ("recovery.restore.independent_backup", "failed"),
        ("recovery.restore.read_previous", None),
        ("recovery.restore.write_new", "failed"),
        ("recovery.restore.read_after_recreation", "skipped"),
        ("stateful.interrupted_migration", "skipped"),
        ("workload.errors", 1),
    ],
)
def test_recovery_does_not_waive_any_measurement(path, value):
    repo, source, build, doc = measured_honcho()
    row = doc["platforms"][ARM]
    *parts, last = path.split(".")
    for part in parts:
        row = row[part]
    row[last] = value
    with pytest.raises(Hold):
        field.measurements(repo, source, build, doc, NOW, {})


@pytest.mark.parametrize("cpu,tag", [(AMD, BROKEN), (AMD, WORKING), (ARM, WORKING)])
@pytest.mark.parametrize("operation", ["rollback", "upgrade"])
def test_every_bootable_predecessor_still_requires_both_operations(cpu, tag, operation):
    repo, source, build, doc = measured_honcho()
    doc["platforms"][cpu]["upgrades"][tag][operation] = "skipped"
    with pytest.raises(Hold):
        field.measurements(repo, source, build, doc, NOW, {})


@pytest.mark.parametrize("app", field.IMAGE_CASES)
def test_operator_cannot_choose_recovery_for_another_history(app):
    repo, source, build = setup(app)
    doc = filled(repo, source, build)
    row = next(iter(doc["platforms"].values()))
    del row["upgrades"][next(iter(source["history"]))]
    row["recovery"] = measured_honcho()[-1]["platforms"][ARM]["recovery"]
    with pytest.raises(Hold):
        field.measurements(repo, source, build, doc, NOW, {})


@pytest.mark.parametrize("app", field.IMAGE_CASES)
def test_only_complete_observations(app, keys):
    repo, source, build = setup(app)
    key, sign = keys
    doc = filled(repo, source, build)
    verified = field.verify(repo, source, build, sign(doc), key, NOW)
    assert field.decide(repo, verified).action == "stage_dockerhub"
    assert verified["receipts"].keys() == build["platforms"].keys()
    with pytest.raises((Hold, ValueError, TypeError)):
        field.verify(
            repo, source, build, sign(field.challenge(repo, source, build)), key, NOW
        )


@pytest.mark.parametrize(
    "fault",
    [
        "tamper",
        "untrusted",
        "bad-key",
        "scope",
        "log",
        "request",
        "errors",
        "platform",
        "rollback",
        "history",
        "time",
        "expired",
        "premature",
        "skipped",
        "provider",
        "receipt",
        "document",
        "old",
        "extra",
        "concurrency",
        "wrong-subject",
        "wrong-build",
        "wrong-reservation",
        "previous",
    ],
)
def test_signed_evidence_cannot_hide_a_missing_test_or_be_replayed(
    fault, keys, tmp_path
):
    repo, origin, proof = setup("gbrain-aio", dual=True)
    key, sign = keys
    doc = filled(repo, origin, proof)
    original = sign(doc)
    sample = doc["platforms"]["linux/arm64"]
    now = NOW
    if fault == "tamper":
        sample["workload"]["records"] = 502
    elif fault == "untrusted":
        key, _ = generate(tmp_path)
    elif fault == "bad-key":
        key += "\n* arbitrary"
    elif fault == "scope":
        original = sign(doc, "another-project")
    elif fault == "log":
        sample["workload"]["receipt"] = None
    elif fault == "request":
        sample["workload"]["requests"] = 0
    elif fault == "errors":
        sample["workload"]["errors"] = 1
    elif fault == "platform":
        del doc["platforms"]["linux/arm64"]
    elif fault == "rollback":
        next(iter(sample["upgrades"].values()))["rollback"] = "skipped"
    elif fault == "history":
        sample["upgrades"].popitem()
    elif fault == "time":
        now -= timedelta(seconds=1)
    elif fault == "expired":
        now += timedelta(hours=73)
    elif fault == "premature":
        doc["measured_at"] = (NOW - timedelta(hours=2)).isoformat()
    elif fault == "skipped":
        sample["stateful"]["interrupted_migration"] = "skipped"
    elif fault == "provider":
        sample["stateful"]["provider_request"] = "pending"
    elif fault == "receipt":
        sample["stateful"]["receipt"] = "fake"
    elif fault == "document":
        doc["docker_man"]["saved"].popitem()
    elif fault == "old":
        doc["docker_man"]["current"] = "failed"
    elif fault == "extra":
        doc["new"] = "unexpected"
    elif fault == "concurrency":
        sample["workload"]["concurrency"] = True
    elif fault == "wrong-subject":
        sample["subject"] = DIGEST
    elif fault == "wrong-build":
        proof["identity"]["id"] = 43
    elif fault == "wrong-reservation":
        proof["reservation"] = "2" * 64
    elif fault == "previous":
        origin["history"]["v1.1.0-aio.1"]["linux/arm64"] = DIGEST
    with pytest.raises(Hold):
        field.verify(
            repo,
            origin,
            proof,
            original if fault in ("scope", "tamper") else sign(doc),
            key,
            now,
        )


def test_signed_escrow_restores_the_same_qualified_graph(tmp_path, keys):
    key, sign = keys
    store, repo, ref, envelope, proof, objects = bundle(tmp_path)
    _, origin, build = setup(repo.name)
    with store.open(*envelope) as f:
        doc = json.load(f)
    with store.open(*proof) as f:
        facts = json.load(f)
    origin["previous"] = doc["previous"]
    origin["indexes"] = facts["approved_source"]["indexes"]
    platform = "linux/amd64"
    origin["history"]["v1.1.1-aio.1"][platform] = facts["attestation"]["document"][
        "platforms"
    ][platform]["upgrades"]["v1.1.1-aio.1"]["from"]
    build.update(
        index=doc["index"],
        platforms=doc["qualification"]["candidate"],
        size=doc["size"],
        artifacts=facts["artifacts"],
    )
    previous = deepcopy(origin)
    external = sign(filled(repo, origin, build))
    pins = [pin for pin in objects if pin not in (envelope, proof)]

    def seal(now):
        return field.seal(store, repo, origin, build, pins, external, key, now)

    sealed = seal(NOW)
    assert sealed == seal(NOW + timedelta(hours=1))
    writer = Service()
    root = archive.save(writer.open(), store, repo, ref, *sealed)
    backup = Service("restore")
    backup.items = deepcopy(writer.items)
    receipt, recovered, observed = archive.restore(
        backup.open(), EvidenceStore(tmp_path / "copy"), repo, ref, root
    )
    assert receipt["origin"] == "restore"
    assert (
        field.recheck(repo, previous, recovered, observed, key)
        == recovered["qualification"]
    )
    recovered["qualification"]["version"] = "v1.2.4-aio.1"
    with pytest.raises(Hold):
        field.recheck(repo, previous, recovered, observed, key)


def assisted(monkeypatch):
    from aio_fleet.checks import check_external_id

    repo, source, build = setup("gbrain-aio")
    state = source["state"]
    state["version"] = build["version"] = "v0.60.881.0-aio.1"
    sha = field.GB_SOURCE
    state["main_sha"] = state["merged_check_sha"] = build["source"] = sha
    state["release_pr"].update(
        merged_sha=sha,
        merged_check_sha=sha,
        merged_external_id=check_external_id(repo, sha=sha, event="push"),
    )
    build["platforms"] = {AMD: field.digest(b"fresh-subject")}
    source["history"] = {
        field.GB_OLD: {AMD: field.GB_OLD_PIN, ARM: DIGEST},
        "v0.60.764.0-aio.1": {AMD: DIGEST, ARM: DIGEST},
        "sha-17b447a07dae69a60b79d58376404eccccb03086": {AMD: DIGEST, ARM: DIGEST},
    }
    source["indexes"] = {k: field.digest(k.encode()) for k in source["history"]}
    source["indexes"]["latest"] = source["indexes"]["v0.60.764.0-aio.1"]
    source["previous"] = dict.fromkeys(
        ("dockerhub", "ghcr"), source["indexes"]["latest"]
    )
    build["identity"]["fleet"] = "b" * 40
    build["reservation"] = field.GB_RESERVATION
    build["facts"] = {
        AMD: {"subject": build["platforms"][AMD], "config": field.digest(b"config")}
    }
    # Only the synthetic origin is substituted. Its hash is fixed before mutations.
    monkeypatch.setattr(field, "GB_ORIGIN", field.digest(_canonical(source)))
    doc = filled(repo, source, build)
    entry = doc["platforms"][AMD]["upgrades"][field.GB_OLD]
    for key in ("upgrade", "rollback", "receipt"):
        del entry[key]
    record = entry["assisted"]
    for part, keys in field.GB_CHECKS.items():
        record[part].update(dict.fromkeys(keys, "passed"))
        record[part]["receipt"] = field.digest(part.encode())
    record["first_observation"] = NOW.isoformat()
    record["refusal"]["reason"] = "Check existing database and home ownership"
    return repo, source, build, doc


def test_assisted_replay_and_escrow(monkeypatch):
    from aio_fleet import previous_image as old
    from aio_fleet import production_publish as pub

    repo, source, build, doc = assisted(monkeypatch)
    monkeypatch.setattr(pub, "current_time", lambda: NOW)
    result = pub.reviewed_state(repo, source, build, doc, recovering=False)
    assert pub.reviewed_state(repo, source, build, doc, recovering=True) == result
    assert field.decide(repo, result).action == "stage_dockerhub"
    row = doc["platforms"][AMD]
    assert (
        result["receipts"][AMD]["assisted"] == row["upgrades"][field.GB_OLD]["assisted"]
    )
    envelope = {
        "index": build["index"],
        "repo": repo.github_repo,
        "qualification": result,
        "previous": source["previous"],
    }
    proof = {**build, "approved_source": source, "attestation": {"document": doc}}
    monkeypatch.setattr(old, "replay", lambda *a, **kw: True)
    assert old.from_bundle(None, envelope, proof, [])
    changed = deepcopy(envelope)
    changed["qualification"]["receipts"][AMD]["assisted"]["restore"]["receipt"] = (
        field.digest(b"other")
    )
    with pytest.raises(Hold, match="Inconsistent assisted recovery receipt"):
        old.from_bundle(None, changed, proof, [])
    del changed["qualification"]["receipts"][AMD]["assisted"]
    with pytest.raises(Hold, match="Inconsistent assisted recovery receipt"):
        old.from_bundle(None, changed, proof, [])
    altered = deepcopy(proof)
    altered["attestation"]["document"]["platforms"][AMD]["upgrades"][field.GB_OLD][
        "assisted"
    ]["prepared"]["receipt"] = field.digest(b"other")
    with pytest.raises(Hold, match="Inconsistent assisted recovery receipt"):
        old.from_bundle(None, envelope, altered, [])
    del row["upgrades"][field.GB_OLD]["assisted"]
    with pytest.raises(Hold):
        old.from_bundle(None, envelope, proof, [])


@pytest.mark.parametrize(
    "fault",
    [
        "main_sha",
        "version",
        "manifest",
        "history",
        "alias",
        "removed",
        "platform",
        "subject",
    ],
)
def test_assisted_identity_drift(monkeypatch, fault):
    _, source, _, _ = assisted(monkeypatch)
    platform, subject = AMD, field.digest(b"fresh-subject")
    if fault in ("main_sha", "version"):
        source["state"][fault] = "other"
    elif fault == "manifest":
        source["history"][field.GB_OLD][AMD] = DIGEST
    elif fault == "history":
        source["history"][field.GB_OLD][ARM] = field.GB_OLD_PIN
    elif fault == "alias":
        source["history"]["old"] = source["history"].pop(field.GB_OLD)
    elif fault == "removed":
        del source["history"][field.GB_OLD]
    elif fault == "platform":
        platform = ARM
    else:
        subject = DIGEST
    with pytest.raises(Hold):
        field.upgrade_plan("gbrain-aio", source, platform, subject)


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("refusal.reason", "timeout"),
        ("refusal.receipt", "garbage"),
        ("prepared.receipt", field.digest(b"refusal")),
        ("restore.receipt", DIGEST),
        ("restore_image", DIGEST),
        ("schema_change", "294->356"),
        ("owner_change", "0:0->997:997"),
        ("postgres", 17),
        ("mode", "automatic"),
        *(
            (stage + "." + name, "failed")
            for stage, names in field.GB_CHECKS.items()
            for name in names
        ),
    ],
)
def test_assisted_evidence_rejections(monkeypatch, path, value):
    repo, source, build, doc = assisted(monkeypatch)
    node = doc["platforms"][AMD]["upgrades"][field.GB_OLD]["assisted"]
    parts = path.split(".")
    for k in parts[:-1]:
        node = node[k]
    node[parts[-1]] = value
    with pytest.raises(Hold):
        field.measurements(
            repo, source, build, doc, NOW, {"review": "registry-publish"}
        )


def test_no_direct_substitution(monkeypatch):
    repo, source, build, doc = assisted(monkeypatch)
    row = doc["platforms"][AMD]["upgrades"]
    for tag in row:
        bad = deepcopy(doc)
        check = bad["platforms"][AMD]["upgrades"][tag]
        if tag == field.GB_OLD:
            del check["assisted"]
            check.update(upgrade="passed", rollback="passed", receipt=DIGEST)
        else:
            check["rollback"] = "failed"
        with pytest.raises(Hold):
            field.measurements(
                repo, source, build, bad, NOW, {"review": "registry-publish"}
            )


@pytest.mark.parametrize(
    "fault",
    [
        "reservation",
        "old-run",
        "prior-controller",
        "config",
        "subject",
        "controller",
        "altered-evidence",
        "signature-route",
        "expired-first",
        "future-first",
        "no-first",
        "timezone",
        "before-build",
        "other-run",
    ],
)
def test_assisted_bound_decision(monkeypatch, fault):
    repo, source, build, doc = assisted(monkeypatch)
    provenance = {"review": "registry-publish"}
    when = NOW
    item = doc["platforms"][AMD]["upgrades"][field.GB_OLD]["assisted"]
    if fault == "reservation":
        build["reservation"] = doc["reservation"] = "c" * 64
    elif fault == "old-run":
        build["identity"]["id"] = 50573091108
        build["build_run"] = doc["build_run"] = "50573091108"
    elif fault == "prior-controller":
        build["identity"]["fleet"] = field.GB_PRIOR_CONTROLLER
    elif fault == "config":
        build["facts"][AMD]["config"] = DIGEST
    elif fault == "subject":
        build["platforms"][AMD] = build["facts"][AMD]["subject"] = field.digest(b"new")
    elif fault == "controller":
        build["identity"]["fleet"] = "d" * 40
    elif fault == "altered-evidence":
        doc["evidence"] = DIGEST
    elif fault == "signature-route":
        provenance = {"attestor": "fixture"}
    elif fault == "expired-first":
        item["first_observation"] = (NOW - timedelta(minutes=30)).isoformat()
        when += timedelta(hours=72)
    elif fault == "future-first":
        item["first_observation"] = (NOW + timedelta(seconds=1)).isoformat()
    elif fault == "no-first":
        item["first_observation"] = None
    elif fault == "timezone":
        item["first_observation"] = NOW.replace(tzinfo=None).isoformat()
    elif fault == "before-build":
        item["first_observation"] = (NOW - timedelta(hours=2)).isoformat()
    else:
        build["identity"]["id"] = 43
        build["build_run"] = "43"
    with pytest.raises(Hold):
        field.measurements(repo, source, build, doc, when, provenance)


def test_assisted_exact_rebuild_and_decision(monkeypatch):
    from aio_fleet import previous_image as old
    from aio_fleet import production_publish as pub

    repo, source, build, doc = assisted(monkeypatch)
    monkeypatch.setattr(pub, "current_time", lambda: NOW)
    state = pub.reviewed_state(repo, source, build, doc, recovering=False)
    digest = state["receipts"][AMD]["decision"]
    assert digest == field.assisted_decision(doc)
    proof = {**build, "approved_source": source, "attestation": {"document": doc}}
    envelope = {
        "index": build["index"],
        "repo": repo.github_repo,
        "qualification": state,
        "previous": source["previous"],
    }
    monkeypatch.setattr(old, "replay", lambda *a, **kw: True)
    for key in ["config", "decision", "peer"]:
        changed = deepcopy(proof)
        other = deepcopy(envelope)
        if key == "config":
            changed["facts"][AMD]["config"] = DIGEST
        elif key == "decision":
            other["qualification"]["receipts"][AMD]["decision"] = DIGEST
        else:
            changed["attestation"]["document"]["docker_man"]["receipt"] = field.digest(
                b"replacement"
            )
        with pytest.raises(Hold):
            old.from_bundle(None, other, changed, [])
    fresh = deepcopy(build)
    fresh["platforms"][AMD] = fresh["facts"][AMD]["subject"] = field.digest(b"rebuild")
    blank = field.challenge(repo, source, fresh)
    assert (
        blank["platforms"][AMD]["upgrades"][field.GB_OLD]["assisted"]["target"]
        == fresh["platforms"][AMD]
    )
    assert blank["evidence"] != doc["evidence"]
    with pytest.raises(Hold):
        pub.reviewed_state(repo, source, fresh, doc, recovering=False)


@pytest.mark.parametrize("fault", ["review", "evidence", "expired", "missing", "naive"])
def test_assisted_escrow_checks_provenance(monkeypatch, fault):
    from aio_fleet import previous_image as old
    from aio_fleet import production_publish as pub
    from aio_fleet.journal import transaction

    repo, source, build, doc = assisted(monkeypatch)
    monkeypatch.setattr(pub, "current_time", lambda: NOW)
    state = pub.reviewed_state(repo, source, build, doc, recovering=False)
    proof = {**build, "approved_source": source, "attestation": {"document": doc}}
    envelope = {
        "index": build["index"],
        "repo": repo.github_repo,
        "qualification": state,
        "previous": source["previous"],
    }
    receipt = state["receipts"][AMD]
    if fault in {"review", "evidence"}:
        del receipt[fault]
    else:
        record = doc["platforms"][AMD]["upgrades"][field.GB_OLD]["assisted"]
        record["first_observation"] = {
            "expired": (NOW - timedelta(days=5)).isoformat(),
            "missing": None,
            "naive": NOW.replace(tzinfo=None).isoformat(),
        }[fault]
        receipt["decision"] = field.assisted_decision(doc)
        receipt["evidence"] = "sha256:" + transaction(doc)
    monkeypatch.setattr(old, "replay", lambda *a, **kw: pytest.fail("unsafe replay"))
    with pytest.raises(Hold):
        old.from_bundle(None, envelope, proof, [])


def test_assisted_lease_renews_both_approvals(monkeypatch):
    from aio_fleet import production_publish as pub

    repo, _, _, _ = assisted(monkeypatch)
    policy = {"controller": {"environment": 77}}
    auth = pub.MigrationAuthority(repo, "read", policy, "a" * 40, 123)
    seen = []
    monkeypatch.setattr(pub.control, "gate", lambda *a, **kw: (policy, "a" * 40, 123))

    def check(*args):
        assert args == ("release-control", 77, 123)
        if seen:
            raise Hold("review revoked")
        seen.append(args)

    monkeypatch.setattr(pub.guard, "environment", check)
    auth.full()
    auth.checked -= 31
    with pytest.raises(Hold, match="review revoked"):
        auth()
