"""Replay compact reports against synthetic archives and real assembled indexes."""

import io
import json
import tarfile
import zipfile

import pytest
from test_qualified_transfer import inputs

from aio_fleet import qualified_transfer as qt
from aio_fleet.transfer_audit import Hold, verify

HEAD = "a" * 40
MERGE = "f" * 40
APP = "gbrain-aio"
CANDIDATE = f"candidate-42-1-{APP}-amd64"


def retain(archive, facts, output):
    with tarfile.open(archive, mode="r:") as tar, zipfile.ZipFile(output, "w") as z:

        def read(key):
            return tar.extractfile("blobs/sha256/" + key[7:]).read()

        selected = {facts[k] for k in ("index", "subject", "sbom", "provenance")}
        selected.update(
            r["digest"] for r in json.loads(read(facts["index"]))["manifests"]
        )
        for key in selected:
            z.writestr(key[7:] + ".json", read(key))


@pytest.fixture
def reports(tmp_path):
    proof = {"head": HEAD, "run": 42, "artifacts": {}}
    jobs = {"plan": {"conclusion": "success"}}
    artifacts = {}
    transfer = {"head": HEAD, "run": 42, "jobs": jobs, "artifacts": artifacts}
    indexes = {}
    for app in qt.FIXTURES:
        directory = tmp_path / app
        directory.mkdir()
        rows = [r for r in qt.matrix()["include"] if r["app"] == app]
        root = inputs(directory, app, [r["arch"] for r in rows])
        raw, platforms = qt.assemble(root, directory / "layout", app, "42", "1", MERGE)
        index = indexes[app] = qt.digest(raw)
        for row in rows:
            arch = row["arch"]
            facts = platforms["linux/" + arch]
            name = f"candidate-42-1-{app}-{arch}"
            path = tmp_path / (name + ".zip")
            retain(root / name / "image.tar", facts, path)
            build = qt.digest(name.encode())
            number = len(artifacts) + 1
            proof["artifacts"][name] = {
                "id": number,
                "build_zip": build,
                "facts": facts,
                "evidence": path.name,
                "checksum": qt.digest(path.read_bytes()),
            }
            artifacts[name] = {"id": number, "digest": build}
            artifacts[name.replace("candidate-", "observation-")] = {"doc": facts}
            label = f" ({app}, {row['sha']}, {arch}, {row['runner']})"
            jobs["build" + label] = {"conclusion": "success"}
            jobs["qualify" + label] = {
                "conclusion": "success",
                "receipt": facts,
                "runtime_ids": [facts["config"]] * (1 if app == "fastcrw-aio" else 2),
            }
            if app != "fastcrw-aio":
                jobs["qualify" + label]["restore"] = {
                    "config": facts["config"],
                    "arch": arch,
                    "source": row["sha"],
                    "app": app,
                    "observations": {
                        key: {}
                        for key in ["original", "recovered", "edited", "restarted"]
                    },
                }
        artifacts[f"transfer-42-1-{app}"] = {
            "doc": {
                "app": app,
                "index": index,
                "platforms": platforms,
                "destinations": list(qt.TARGETS),
            }
        }
        jobs[f"transfer ({app})"] = {
            "conclusion": "success",
            "summary": [[app, index]],
            "reads": [[target, index, "11"] for target in qt.TARGETS],
        }

    def audit(pin=None):
        p, t = tmp_path / "proof.json", tmp_path / "transfer.json"
        p.write_bytes(qt.encode(proof))
        t.write_bytes(qt.encode(transfer))
        return verify(
            p,
            t,
            proof_digest=pin or qt.digest(p.read_bytes()),
            transfer_digest=qt.digest(t.read_bytes()),
            run="42",
            attempt="1",
            head=HEAD,
            revision=MERGE,
        )

    return proof, transfer, audit, indexes


def test_complete_matrix(reports):
    _, _, audit, indexes = reports
    assert audit() == indexes
    with pytest.raises(Hold, match="pin"):
        audit(qt.digest(b"different"))


@pytest.mark.parametrize(
    "fault",
    [
        "head",
        "run",
        "attempt",
        "revision",
        "artifact",
        "extra",
        "runtime",
        "restore",
        "duplicate_id",
        "unexpected_job",
        "job",
        "mixed",
        "forged",
        "readback",
        "path",
        "object",
        "subject",
        "config",
    ],
)
def test_reject_rehashed_reports(tmp_path, reports, fault):
    proof, transfer, audit, _ = reports
    item = proof["artifacts"][CANDIDATE]
    facts = item["facts"]
    jobs = transfer["jobs"]
    job = jobs[f"transfer ({APP})"]
    report = transfer["artifacts"][f"transfer-42-1-{APP}"]["doc"]
    other = qt.digest(b"other")
    if fault == "head":
        transfer["head"] = MERGE
    elif fault == "run":
        facts["fleet_run"] = "43"
    elif fault == "attempt":
        facts["attempt"] = "2"
    elif fault == "revision":
        facts["fleet_revision"] = HEAD
    elif fault == "artifact":
        item["id"] += 1
    elif fault == "extra":
        transfer["artifacts"]["unsolicited"] = {}
    elif fault == "restore":
        next(v for v in jobs.values() if v.get("receipt") is facts)["restore"][
            "arch"
        ] = "arm64"
    elif fault == "duplicate_id":
        transfer["artifacts"][CANDIDATE]["id"] = item["id"] = 1
    elif fault == "unexpected_job":
        jobs["other"] = {"conclusion": "failure"}
    elif fault == "runtime":
        next(v for k, v in jobs.items() if k.startswith("qualify"))["runtime_ids"] = [
            other
        ]
    elif fault == "job":
        job["conclusion"] = "skipped"
    elif fault == "mixed":
        report["platforms"]["linux/arm64"] = facts
    elif fault == "forged":
        # Both readbacks and the receipt agree, but the descriptors don't.
        report["index"] = job["summary"][0][1] = other
        for read in job["reads"]:
            read[1] = other
    elif fault == "readback":
        job["reads"].pop()
    elif fault == "path":
        item["evidence"] = "../" + item["evidence"]
    elif fault == "object":
        path = tmp_path / item["evidence"]
        with (
            zipfile.ZipFile(io.BytesIO(path.read_bytes())) as original,
            zipfile.ZipFile(path, "w") as out,
        ):
            for name in original.namelist():
                data = original.read(name)
                out.writestr(
                    name, data + b" " if name.startswith(facts["sbom"][7:]) else data
                )
        item["checksum"] = qt.digest(path.read_bytes())
    elif fault == "subject":
        facts["subject"] = other
    elif fault == "config":
        facts["config"] = other
        for row in jobs.values():
            if row.get("receipt") is facts:
                row["runtime_ids"] = [other, other]
                row["restore"]["config"] = other
    with pytest.raises(Hold):
        audit()
