"""Exercise review-only qualification against synthetic Actions jobs and ZIPs."""

import json
import zipfile
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_dind_lab import candidate, source
from test_dind_profile import XML
from test_hosted_receipts import actions

from aio_fleet import dind_lab as lab
from aio_fleet.promotion import Hold


def baseline():
    row = source()
    latest, old = row["versions"]
    index = lab.digest(b"index")
    row.update(
        indexes={latest: index, old: lab.digest(b"old"), "latest": index},
        previous=dict.fromkeys(("ghcr", "dockerhub"), index),
    )
    return row


def test_later_patch_requires_no_enrollment(monkeypatch):
    profile, cases = lab.dm.profile()
    cases["00"]["source"] = lab.digest(XML)[7:]
    monkeypatch.setattr(lab.dm, "profile", lambda: (profile, cases))
    row = baseline()
    for version in ("v0.60.896.0-aio.1", "v0.60.897.0-aio.1"):
        preview = lab.prospective(version, XML, XML.replace(b"old", b"notes"), row)
        assert preview["kind"] == "gbrain-dind-preview-v1"
        assert preview["plan"]["phases"] == list(lab.PHASES)
        assert list(preview["plan"]["manifests"]) == row["versions"]
        assert lab.dm.selection({"repo": lab.policy.APP, "version": version}) is None
        with pytest.raises(Hold):
            lab.recheck(lab._canonical(preview))
    with pytest.raises(Hold):
        lab.prospective(version, XML, XML.replace(b"true", b"false"), row)
    cases["01"]["revision"] = "c" * 40
    with pytest.raises(Hold):
        lab.prospective(version, XML, XML, row)


@pytest.mark.parametrize(
    "fault",
    [
        "downgrade",
        "line",
        "platform",
        "duplicate",
        "legacy",
        "latest",
        "registry",
        "unknown",
        "order",
    ],
)
def test_no_unknown_upgrade_pair(fault):
    row = baseline()
    version = "v0.60.896.0-aio.1"
    first, last = row["versions"]
    if fault == "downgrade":
        version = "v0.60.891.0-aio.1"
    if fault == "line":
        version = "v0.61.896.0-aio.1"
    if fault == "platform":
        row["history"][last]["linux/arm64"] = lab.digest(b"arm")
    if fault == "duplicate":
        row["history"][last] = row["history"][first]
    if fault == "legacy":
        row["history"][last][lab.policy.CPU] = lab.digest(b"swapped")
    if fault == "latest":
        row["indexes"]["latest"] = row["indexes"][last]
    if fault == "registry":
        row["previous"]["ghcr"] = lab.digest(b"different")
    if fault == "unknown":
        tag = "v0.60.881.0-aio.1"
        row["versions"][1] = tag
        del row["history"][last]
        row["history"][tag] = {lab.policy.CPU: lab.digest(b"unreviewed")}
        row["indexes"][tag] = row["indexes"].pop(last)
    if fault == "order":
        row["versions"].reverse()
        row["floor"] = last
    with pytest.raises(Hold):
        lab.profile_plan(version, row)


def test_reserved_source_is_derived_from_closed_history():
    origin = {**baseline(), "base": "f" * 40}
    newest, old = origin["versions"]
    bound = {**deepcopy(origin), "state": {"source_pr": {"base": origin["base"]}}}
    data = {
        "floor": newest,
        "active": {
            "claim": {
                "origin": lab.transaction(origin),
                "plan": {"previous": [newest, old]},
            },
            "origin": origin,
            "records": {"source": bound},
        },
        "last": {
            "claim": {"version": newest, "plan": {"previous": [old]}},
            "image": {
                "index": origin["indexes"][newest],
                "platforms": origin["history"][newest],
            },
            "records": {"listing": {"verified": True}, "source": deepcopy(origin)},
        },
    }
    assert lab.bound_history(data) == bound
    bound["history"][old][lab.policy.CPU] = lab.digest(b"replacement")
    with pytest.raises(Hold):
        lab.bound_history(data)
    # Even a matching rewritten claim cannot override the previously closed floor.
    origin["history"] = bound["history"]
    data["active"]["claim"]["origin"] = lab.transaction(origin)
    with pytest.raises(Hold):
        lab.bound_history(data)


START = 1798761600
RUNS = {"matrix": 1000, "checks": 1001}
HEAD = "f" * 40


def files(phase, build, ident, row):
    """Only measurements are fake. The script rendering and validators are real."""
    cfg = build["facts"][lab.policy.CPU]["config"]
    if phase == "matrix":
        traces = lab.parse(Path(lab.REFERENCE.traces).read_bytes())
        cases = {}
        t = START
        for key, trace in sorted(traces.items()):
            launches = {}
            for stage in (
                ["fresh", "verify"] if key == "00" else ["write", "edit", "verify"]
            ):
                launches[stage] = {
                    "id": lab.digest(str(t).encode()),
                    "start": t,
                    "end": t + 3,
                    "ready": 2,
                    "stop": 1,
                    "peak": 4000,
                }
                t += 3
            cases[key] = {"trace": trace, "launches": launches, "mutations": 8}
        return {
            "observations.json": {
                "cases": cases,
                "config": cfg,
                "engine": "28.5.2",
                "layers": lab.dm.pin({"layers": [build["index"]]}),
            }
        }
    if phase == "supplement":
        common = {
            "run": ident["run"],
            "build": ident["build"],
            "session_hash": "1" * 64,
            "image": cfg,
        }
        return {
            key + ".json": dict(test=key, **common, **facts)
            for key, facts in {
                "bridge": {
                    "port": 43100,
                    "anonymous": 401,
                    "conflict": True,
                    "reads": 18,
                    "tls": True,
                    "scoped": True,
                    "overlap": 6,
                    "ready_ms": [1, 2, 3],
                },
                "transaction": {
                    "active": True,
                    "committed": True,
                    "pending": False,
                    "clean": True,
                    "control": True,
                    "restarted": True,
                    "recreated": True,
                    "stop_ms": [1, 2, 3],
                },
                "custom_owner": {
                    "uid": 1317,
                    "gid": 1428,
                    "service_uid": 99,
                    "service_gid": 100,
                    "read_only": True,
                    "retained": True,
                    "edited": True,
                    "denied": True,
                    "quiescent": True,
                    "automation_off": True,
                    "verified_mounts": True,
                },
            }.items()
        }
    names = {
        "history": ["history"],
        "continuity": ["continuity"],
        "models": ["decision", "provider", "semantic", "options"],
        "workload": ["consent", "segment", "backupcheck", "workload", "verify"],
    }[phase]
    extra = {
        "history": {
            "recovered": 7,
            "retrieved": 28,
            "transfers": [2, 1],
            "snapshots": 9,
        },
        "continuity": {"verified": lab.predecessors(row, build).splitlines()},
        "models": {
            "pins": {
                k: lab.digest((lab.ROOT / "weights" / (k + ".json")).read_bytes())[7:]
                for k in ("gem", "d1")
            }
        },
        "workload": {
            "metrics": {
                "requests": 180,
                "concurrency": 3,
                "records": 180,
                "final_records": 186,
                "errors": 0,
                "peak_bytes": 5000,
                "growth_bytes": 800,
                "triple_overlap": 60,
            }
        },
    }[phase]
    return {"outcome.json": dict(observations=dict.fromkeys(names, "b" * 64), **extra)}


def stamp(seconds):
    return datetime.fromtimestamp(START + seconds, UTC).isoformat()


def service(tmp_path, build, config, row):
    _, _, template = actions()
    data = {
        "workflows/dind-qualification.yml": {
            "id": 1,
            "path": lab.WORKFLOW,
            "state": "active",
        }
    }
    paths = {}
    for group, phases in lab.GROUPS.items():
        run = RUNS[group]
        root = f"runs/{run}"
        data[root] = dict(
            template["runs/42"],
            id=run,
            head_sha=build["identity"]["fleet"],
            path=lab.WORKFLOW,
            updated_at=stamp(150),
        )
        jobs, arts = [], []
        for phase in phases:
            out = tmp_path / phase
            out.mkdir()
            ident = lab.identity(out, phase, run, build, row, HEAD, config, "kit")
            archive = out / "example.zip"
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("identity.json", lab._canonical(ident))
                z.writestr(
                    "telemetry",
                    "".join(f"{START + i} 3000000 2000000 32000\n" for i in range(130)),
                )
                for name, doc in files(phase, build, ident, row).items():
                    z.writestr(name, json.dumps(doc, sort_keys=True))
            i = len(paths) + 10
            paths[i] = archive
            jobs.append(
                {
                    "id": i + 100,
                    "run_id": run,
                    "run_attempt": 1,
                    "head_sha": ident["controller"],
                    "name": phase,
                    "labels": ["ubuntu-24.04"],
                    "runner_group_name": "GitHub Actions",
                    "status": "completed",
                    "conclusion": "success",
                    "started_at": stamp(-1),
                    "completed_at": stamp(147),
                    "steps": [
                        {"name": n, "status": "completed", "conclusion": "success"}
                        for n in lab.STEPS
                    ],
                }
            )
            arts.append(
                {
                    "id": i,
                    "name": f"dind-{run}-1-{phase}",
                    "size_in_bytes": archive.stat().st_size,
                    "expired": False,
                    "digest": lab.digest(archive.read_bytes()),
                    "workflow_run": {
                        "id": run,
                        "head_sha": ident["controller"],
                        "head_branch": "main",
                        "repository_id": lab.hosted.FLEET_ID,
                        "head_repository_id": lab.hosted.FLEET_ID,
                    },
                }
            )
        data[root + "/attempts/1/jobs?per_page=100"] = {
            "total_count": len(jobs),
            "jobs": jobs,
        }
        data[root + "/artifacts?per_page=100"] = {
            "total_count": len(arts),
            "artifacts": arts,
        }
    return data, paths


def test_collect_and_recheck_all_six(tmp_path, monkeypatch):
    build, config = candidate()
    build["reservation"] = "f" * 64
    build["identity"]["completed"] = stamp(-20)
    row = baseline()
    row["state"] = {"version": build["version"], "main_sha": build["source"]}
    monkeypatch.setattr(lab, "config_bytes", lambda *_: config)
    monkeypatch.setattr(lab, "fixtures", lambda *_: "kit")
    data, paths = service(tmp_path, build, config, row)

    def reconstruct(key, run, runs):
        assert (key, run, runs) == (build["reservation"], 941, RUNS)
        return lab.collect(
            None,
            build,
            row,
            HEAD,
            runs,
            datetime.fromisoformat(stamp(151)),
            get=data.__getitem__,
            download=lambda _, art: paths[art["id"]],
        )

    monkeypatch.setattr(lab, "review", reconstruct)
    report = reconstruct(build["reservation"], 941, RUNS)
    assert set(report["results"]) == set(lab.PHASES)
    assert report["summary"]["launches"] == 38
    assert report["summary"]["mutations"] == 104
    assert report["summary"]["retrievals"] == 28
    raw = lab._canonical(report)
    assert lab.recheck(raw) == report
    report["summary"]["records"] += 1
    with pytest.raises(Hold, match="differs"):
        lab.recheck(lab._canonical(report))
    job = data["runs/1001/attempts/1/jobs?per_page=100"]["jobs"][0]
    original = job["id"]
    job["id"] = data["runs/1000/attempts/1/jobs?per_page=100"]["jobs"][0]["id"]
    with pytest.raises(Hold, match="distinct hosted jobs"):
        lab.recheck(raw)
    job["id"] = original
    data["runs/1001/artifacts?per_page=100"]["artifacts"][0]["expired"] = True
    with pytest.raises(Hold):
        lab.recheck(raw)


def test_escrow_only_complete_verified_archives(tmp_path):
    from io import BytesIO

    store = lab.EvidenceStore(tmp_path / "evidence")
    report = {"kind": lab.REVIEW, "receipts": {}}
    target = tmp_path / "review"
    for group, phases in lab.GROUPS.items():
        run = RUNS[group]
        artifacts = {}
        report["receipts"][group] = {"id": run, "artifacts": artifacts}
        for phase in phases:
            raw = phase.encode()
            pin = lab.digest(raw), len(raw)
            artifacts[f"dind-{run}-1-{phase}"] = {"digest": pin[0], "size": pin[1]}
            if phase == lab.PHASES[-1]:
                with pytest.raises(Hold):
                    lab.retain(store, report, target)
                assert not target.exists()
            store.ingest(BytesIO(raw), *pin)

    lab.retain(store, report, target)
    expected = {phase + ".zip": phase.encode() for phase in lab.PHASES}
    assert {p.name: p.read_bytes() for p in target.iterdir()} == expected
    original = target.stat().st_ino
    lab.retain(store, report, target)
    assert target.stat().st_ino == original
    alias = tmp_path / "alias"
    alias.symlink_to(target, target_is_directory=True)
    with pytest.raises(Hold):
        lab.retain(store, report, alias)
    extra = target / "extra"
    extra.touch()
    with pytest.raises(Hold):
        lab.retain(store, report, target)
    extra.unlink()
    models = target / "models.zip"
    original = tmp_path / "original"
    models.rename(original)
    with pytest.raises(Hold):
        lab.retain(store, report, target)
    models.symlink_to(original)
    with pytest.raises(Hold):
        lab.retain(store, report, target)
    models.unlink()
    models.write_bytes(b"broken")
    with pytest.raises(Hold):
        lab.retain(store, report, target)
    assert models.read_bytes() == b"broken"
    with pytest.raises(Hold):
        lab.retain(store, report, Path.cwd() / "in-checkout")


@pytest.mark.parametrize("fault", ["native", "ledger", "app", "expired", "none"])
def test_review_rechecks_before_retention(tmp_path, monkeypatch, fault):
    from types import SimpleNamespace

    build, _ = candidate()
    fleet = build["identity"]["fleet"]
    source = baseline()
    report = {"summary": {"review_until": 0 if fault == "expired" else 2**40}}
    monkeypatch.setattr(lab, "clean", lambda _: None)
    monkeypatch.setattr(lab, "live", lambda *_: (build, source, HEAD))
    monkeypatch.setattr(lab, "collect", lambda *_: report)
    monkeypatch.setattr(lab.release_origin, "validate", lambda *_: None)
    monkeypatch.setattr(
        lab.hosted, "observe", lambda *_: {} if fault == "native" else build["identity"]
    )
    monkeypatch.setattr(
        lab, "Ledger", lambda _: SimpleNamespace(head="" if fault == "ledger" else HEAD)
    )
    app = "" if fault == "app" else build["source"]
    monkeypatch.setattr(
        lab, "tip", {lab.REPOSITORY: fleet, lab.policy.APP: app}.__getitem__
    )
    retained = []
    monkeypatch.setattr(
        lab, "retain", lambda store, doc, path: retained.append((doc, path))
    )
    target = tmp_path / "store"
    if fault == "none":
        assert lab.review("f" * 64, 941, RUNS, archives=target) == report
        assert retained == [(report, target)]
    else:
        with pytest.raises(Hold):
            lab.review("f" * 64, 941, RUNS, archives=target)
        assert not retained
