"""Reconstruct loopback transfer indexes from retained native evidence, offline.

Supply independently trusted SHA-256 pins for the archive audit and Actions
reports. These bind the original build ZIP identities and qualification jobs.
The compact evidence omits runtime layers and cannot requalify or publish.
"""

import argparse
import io
import json
import re
import zipfile
from pathlib import Path

from aio_fleet.candidate_rehearsal import FIXTURES, matrix
from aio_fleet.image_statements import LIMIT, statement_set
from aio_fleet.promotion import Hold
from aio_fleet.public_release import DIGEST, SHA
from aio_fleet.qualified_transfer import INDEX, TARGETS, digest, encode


def _unique(pairs):
    doc = dict(pairs)
    if len(doc) != len(pairs):
        raise Hold("Duplicate JSON key")
    return doc


def _pinned(path, pin, limit):
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= limit:
        raise Hold("Invalid evidence file")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit or digest(data) != pin:
        raise Hold("Evidence file differs from pin")
    return data


def _native(directory, item, app, platform):
    facts = item["facts"]
    filename = item["evidence"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]+\.zip", filename):
        raise Hold("Invalid evidence filename")
    raw = _pinned(directory / filename, item["checksum"], 5 * LIMIT)
    objects = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        if len(archive.infolist()) != 5:
            raise Hold("Require five retained objects per native image")
        for entry in archive.infolist():
            if not 0 < entry.file_size <= LIMIT:
                raise Hold("Invalid retained object size")
            data = archive.read(entry)
            key = digest(data)
            if key in objects or entry.orig_filename != key[7:] + ".json":
                raise Hold("Duplicate or misidentified object")
            json.loads(data, object_pairs_hook=_unique)
            objects[key] = data

    def read(kind, key):
        return objects[key]

    subject = facts["subject"]
    record = statement_set(
        app, FIXTURES[app][0], facts["index"], {platform: subject}, read
    )[platform]
    if any(facts[k] != v for k, v in record.items()):
        raise Hold("Unmatched native statements")
    descriptors = json.loads(objects[facts["index"]])["manifests"]
    (image,) = [d for d in descriptors if d["digest"] == subject]
    (attestation,) = [d for d in descriptors if d["digest"] != subject]
    if (
        image["size"] != len(objects[subject])
        or json.loads(objects[subject])["config"]["digest"] != facts["config"]
        or not DIGEST.fullmatch(facts["config"])
        or any("urls" in d for d in descriptors)
    ):
        raise Hold("Unmatched runtime image")
    return image, attestation


def _verify(directory, proof, transfer, run, attempt, head, revision):
    if (
        not all(re.fullmatch("[1-9][0-9]*", n) for n in (run, attempt))
        or not SHA.fullmatch(head)
        or not SHA.fullmatch(revision)
        or any(
            doc["head"] != head or str(doc["run"]) != run for doc in (proof, transfer)
        )
    ):
        raise Hold("Different workflow identity")

    checked_jobs = set()

    def job(name):
        checked_jobs.add(name)
        row = transfer["jobs"][name]
        if row["conclusion"] != "success":
            raise Hold("Unsuccessful job")
        return row

    job("plan")
    indexes = {}
    artifacts = transfer["artifacts"]
    expected = set()
    build_ids = set()
    for app in FIXTURES:
        prefix = f"{run}-{attempt}-{app}"
        images, statements, platforms = [], [], {}
        for row in matrix()["include"]:
            if row["app"] != app:
                continue
            arch = row["arch"]
            platform = "linux/" + arch
            suffix = f"{prefix}-{arch}"
            candidate = "candidate-" + suffix
            observation = "observation-" + suffix
            expected.update([candidate, observation])
            item = proof["artifacts"][candidate]
            facts = item["facts"]
            label = f" ({app}, {row['sha']}, {arch}, {row['runner']})"
            job("build" + label)
            qualification = job("qualify" + label)
            identity = {
                "app": app,
                "platform": platform,
                "fleet_run": run,
                "attempt": attempt,
                "fleet_revision": revision,
            }
            if (
                any(facts[k] != v for k, v in identity.items())
                or not re.fullmatch("[a-f0-9]{64}", facts["archive_sha256"])
                or not DIGEST.fullmatch(item["build_zip"])
                or item["build_zip"] != artifacts[candidate]["digest"]
                or type(item["id"]) is not int
                or item["id"] <= 0
                or item["id"] in build_ids
                or item["id"] != artifacts[candidate]["id"]
                or facts != artifacts[observation]["doc"]
                or facts != qualification["receipt"]
                or qualification["runtime_ids"]
                != [facts["config"]] * (1 if app == "fastcrw-aio" else 2)
            ):
                raise Hold("Mismatched qualification or build")
            build_ids.add(item["id"])
            if app in ("gbrain-aio", "honcho-aio"):
                restore = qualification["restore"]
                if (
                    restore["config"] != facts["config"]
                    or restore["arch"] != arch
                    or restore["source"] != row["sha"]
                    or restore["app"] != app
                    or set(restore["observations"])
                    != {"original", "recovered", "edited", "restarted"}
                ):
                    raise Hold("Mismatched restore evidence")
            image, attestation = _native(directory, item, app, platform)
            images.append(image)
            statements.append(attestation)
            platforms[platform] = facts

        if len({d["digest"] for d in images}) != len(images):
            raise Hold("Duplicate runtime subject")
        index = digest(
            encode(
                {
                    "schemaVersion": 2,
                    "mediaType": INDEX,
                    "manifests": images + statements,
                }
            )
        )
        name = "transfer-" + prefix
        expected.add(name)
        receipt = job(f"transfer ({app})")
        reads = receipt["reads"]
        if (
            artifacts[name]["doc"]
            != {
                "app": app,
                "index": index,
                "platforms": platforms,
                "destinations": list(TARGETS),
            }
            or receipt["summary"] != [[app, index]]
            or not re.fullmatch("[1-9][0-9]*", reads[0][2])
            or reads != [[target, index, reads[0][2]] for target in TARGETS]
        ):
            raise Hold("Combined index or destination readback mismatch")
        indexes[app] = index
    if set(transfer["jobs"]) != checked_jobs:
        raise Hold("Unexpected job set")
    if set(artifacts) != expected or set(proof["artifacts"]) != {
        k for k in expected if k.startswith("candidate-")
    }:
        raise Hold("Unexpected artifact set")
    return indexes


def verify(
    proof, transfer, *, proof_digest, transfer_digest, run, attempt, head, revision
):
    """Verify the entire fixture matrix for a pinned PR head and test merge."""
    try:
        return _verify(
            proof.parent,
            json.loads(_pinned(proof, proof_digest, LIMIT), object_pairs_hook=_unique),
            json.loads(
                _pinned(transfer, transfer_digest, LIMIT), object_pairs_hook=_unique
            ),
            run,
            attempt,
            head,
            revision,
        )
    except (
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        ValueError,
        OSError,
        zipfile.BadZipFile,
    ) as exc:
        raise Hold("Malformed transfer evidence") from exc


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("proof", type=Path)
    parser.add_argument("transfer", type=Path)
    for key in (
        "proof-digest",
        "transfer-digest",
        "run",
        "attempt",
        "head",
        "revision",
    ):
        parser.add_argument("--" + key, required=True)
    print(json.dumps(verify(**vars(parser.parse_args())), sort_keys=True))
