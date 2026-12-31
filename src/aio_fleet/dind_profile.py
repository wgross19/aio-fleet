"""Prepare a *shadow* GBrain matrix without editing or enrolling the v1 profile."""

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml
from defusedxml.ElementTree import fromstring

from aio_fleet import dind_policy as policy
from aio_fleet import docker_manager as dm
from aio_fleet.promotion import Hold
from aio_fleet.public_release import DIGEST, SHA
from aio_fleet.qualified_transfer import digest
from aio_fleet.sealed_transfer import _unique


def interface(raw):
    # Allow only a single text-only changelog to vary. Compare even defaults,
    # whitespace and masked fields byte for byte. Do not learn a new oracle.
    tree = fromstring(raw, forbid_dtd=True)
    changes = tree.findall("Changes")
    if (
        len(changes) != 1
        or len(changes[0])
        or not (changes[0].text or "").strip()
        or raw.count(b"<Changes>") != 1
        or raw.count(b"</Changes>") != 1
    ):
        raise Hold("Expected one plain release history")
    left, _, rest = raw.partition(b"<Changes>")
    text, _, right = rest.partition(b"</Changes>")
    if b"<" in text:
        raise Hold("Unexpected changelog markup")
    return left, right


def compatible(baseline, xml):
    """Keep the saved case matrix aligned with the current reviewed inventory."""
    profile, cases = dm.profile()
    reference = policy.RULES[policy.SOURCE]
    groups = yaml.safe_load(Path("tests/fixtures/catalog-history.yml").read_bytes())[
        "gbrain-aio"
    ]["history"]
    saved = sorted(rev for group in groups for rev in group["revisions"])
    if (
        profile != reference.harness
        or digest(Path(reference.traces).read_bytes()) != reference.reference
        or cases["00"]["revision"] != policy.SOURCE
        or sorted(v["revision"] for k, v in cases.items() if k != "00") != saved
        or len(set(saved)) != 12
        or digest(baseline) != "sha256:" + cases["00"]["source"]
        or interface(xml) != interface(baseline)
    ):
        raise Hold("Re-review harness or Docker Manager interface")
    return cases


def material(build, baseline, xml):
    cases = compatible(baseline, xml)
    reference = policy.RULES[policy.SOURCE]
    ident = build["identity"]
    platforms = build["platforms"]
    cpu = policy.CPU
    facts = build["facts"][cpu]
    version = re.fullmatch(
        r"v(\d{1,6}\.\d{1,6}\.\d{1,6}\.\d{1,6})-aio\.[1-9]\d{0,5}",
        build["version"],
        re.ASCII,
    )
    if (
        not version
        or build["repo"] != policy.APP
        or not SHA.fullmatch(build["source"])
        or not SHA.fullmatch(ident["fleet"])
        or type(ident["attempt"]) is not int
        or ident["attempt"] != 1
        or type(ident["id"]) is not int
        or ident["id"] <= 0
        or str(ident["id"]) != build["build_run"]
        or not DIGEST.fullmatch(build["index"])
        or set(platforms) != {cpu}
        or not DIGEST.fullmatch(platforms[cpu])
        or facts["subject"] != platforms[cpu]
        or not DIGEST.fullmatch(facts["config"])
    ):
        raise Hold("Expected one exact first-attempt AMD64 build")
    cases["00"].update(revision=build["source"], source=digest(xml)[7:])
    # Keep the reviewed schema, historical images, normalization and mutation
    # tests fixed. The original v1 files are also needed for retained replay.
    files = {p.name: p.read_bytes() for p in dm.ROOT.iterdir() if p.is_file()}
    if dm.pin({k: digest(v) for k, v in files.items()}) != reference.harness:
        raise Hold("Profile changed during preparation")
    original = reference.version.removeprefix("v").split("-aio.")[0]
    needle = b'"native":"' + original.encode() + b'"'
    if files["register.sh"].count(needle) != 1:
        raise Hold("Unexpected runtime receipt check")
    files["register.sh"] = files["register.sh"].replace(
        needle, b'"native":"' + version[1].encode() + b'"'
    )
    files["matrix.json"] = json.dumps(cases, indent=2).encode()
    return files


def prepare(build, baseline, inputs, output, daemon):
    files = material(build, baseline.read_bytes(), (inputs / "00.xml").read_bytes())
    with tempfile.TemporaryDirectory() as tmp:
        for name, data in files.items():
            (Path(tmp) / name).write_bytes(data)
        subprocess.run(
            [
                sys.executable,
                "-IB",
                str(Path(tmp) / "prepare.py"),
                str(inputs),
                str(output),
                build["facts"][policy.CPU]["config"],
                daemon,
            ],
            check=True,
            timeout=60,
        )
    print(
        "Shadow only. No admission.",
        dm.pin(build),
        digest((output / "kit.sha").read_bytes()),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("identity", "baseline", "inputs", "output"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("daemon")
    args = parser.parse_args()
    prepare(
        json.loads(args.identity.read_bytes(), object_pairs_hook=_unique),
        args.baseline,
        args.inputs,
        args.output,
        args.daemon,
    )
