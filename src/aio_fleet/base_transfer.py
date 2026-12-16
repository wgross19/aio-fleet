"""Transfer the reviewed base OCI index. No application code or package imports."""

import argparse
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

PUBLIC = ("docker.io/dub19/aio-base", "ghcr.io/wgross19/aio-base")
LOCAL = ("127.0.0.1:5111/factory/base", "127.0.0.1:5112/factory/base")
REPO = "wgross19/aio-fleet"
# Review both pins in a PR after each completed base release. A missing
# package or first publication requires a separate enrollment procedure.
BASELINE = "s6-3.2.1.0"
PREVIOUS = "sha256:203e643ac3360e7c0930aa007fcaa0780d69cb068b5ce1bfe55bf1dfa4f36126"


def check_main():
    sha = os.environ["GITHUB_SHA"]
    if (
        os.getenv("GITHUB_EVENT_NAME") not in {"push", "workflow_dispatch"}
        or os.getenv("GITHUB_REF") != "refs/heads/main"
        or os.getenv("GITHUB_WORKFLOW_REF")
        != REPO + "/.github/workflows/aio-base.yml@refs/heads/main"
        or os.getenv("RUNNER_ENVIRONMENT") != "github-hosted"
        or not re.fullmatch("[a-f0-9]{40}", sha)
    ):
        raise RuntimeError("Only reviewed Fleet main can publish")
    current = subprocess.check_output(
        [
            "git",
            "ls-remote",
            "--exit-code",
            "https://github.com/" + REPO + ".git",
            "refs/heads/main",
        ],
        timeout=30,
        text=True,
    )
    if current.strip() != sha + "\trefs/heads/main":
        raise RuntimeError("Fleet main advanced during review")


def inspect(ref, local=False):
    cmd = ["/usr/bin/skopeo", "inspect", "--raw"]
    if local:
        cmd.append("--tls-verify=false")
    result = subprocess.run([*cmd, ref], check=False, capture_output=True, timeout=90)
    if result.returncode:
        if ref.startswith("docker://") and b"manifest unknown" in result.stderr.lower():
            return None
        raise RuntimeError("Cannot establish manifest identity")
    return result.stdout


def verify_archive(path, checksum, digest):
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != checksum:
            raise RuntimeError("Archive changed since build")
    raw = inspect("oci-archive:" + str(path))
    if "sha256:" + hashlib.sha256(raw).hexdigest() != digest:
        raise RuntimeError("Unexpected OCI index")
    index = json.loads(raw)
    platforms = set()
    attached = set()
    for entry in index["manifests"]:
        platform = entry["platform"]
        pair = (platform["os"], platform["architecture"])
        if not re.fullmatch("sha256:[a-f0-9]{64}", entry["digest"]):
            raise RuntimeError("Invalid descriptor")
        if pair == ("unknown", "unknown"):
            tags = entry["annotations"]
            if tags["vnd.docker.reference.type"] != "attestation-manifest":
                raise RuntimeError("Unexpected metadata")
            attached.add(tags["vnd.docker.reference.digest"])
        else:
            platforms.add(pair)
    if (
        index["schemaVersion"] != 2
        or len(index["manifests"]) != 4
        or len({x["digest"] for x in index["manifests"]}) != 4
        or platforms != {("linux", "amd64"), ("linux", "arm64")}
        or len(attached) != 2
        or attached
        != {x["digest"] for x in index["manifests"] if x["platform"]["os"] == "linux"}
    ):
        raise RuntimeError("Incomplete base image or evidence")
    return raw


def baseline(read, raw, tag):
    moved = False
    for name in PUBLIC:
        old = read(name, BASELINE)
        if not old or "sha256:" + hashlib.sha256(old).hexdigest() != PREVIOUS:
            raise RuntimeError("Unverified previous version. Stop for enrollment.")
        current = read(name, "latest")
        if current not in (old, raw):
            raise RuntimeError("Unreviewed previous latest")
        moved |= current != old
    if moved and any(read(name, tag) != raw for name in PUBLIC):
        raise RuntimeError("Partial move without both verified versions")


def transfer(path, raw, tag, *, publish=False, preflight=False):
    if not re.fullmatch(r"s6-[0-9]+(?:\.[0-9]+){3}", tag):
        raise RuntimeError("Unexpected version tag")
    if publish:
        version = tuple(map(int, tag[3:].split(".")))
        previous = tuple(map(int, BASELINE[3:].split(".")))
        if version <= previous and (
            tag != BASELINE or "sha256:" + hashlib.sha256(raw).hexdigest() != PREVIOUS
        ):
            raise RuntimeError(
                "Require a newer base version or the exact reviewed baseline"
            )
    targets = PUBLIC if publish else LOCAL

    def read(name, version):
        return inspect("docker://" + name + ":" + version, local=not publish)

    if publish:
        baseline(read, raw, tag)
    for name in targets:
        if read(name, tag) not in (None, raw):
            raise RuntimeError(
                "Existing version differs. Review and bump the base version."
            )
    if preflight:
        return
    for version in (tag, "latest"):
        for name in targets:
            if version == "latest" and any(read(t, tag) != raw for t in targets):
                raise RuntimeError("Both version tags must be verified")
            prior = read(name, version)
            if prior == raw:
                continue
            if version == tag and prior is not None:
                raise RuntimeError("Version moved during transfer")
            cmd = ["/usr/bin/skopeo", "copy", "--all", "--preserve-digests"]
            if publish:
                check_main()
                baseline(read, raw, tag)
                # The other registry can change while rechecking main or
                # the baseline, even before the first latest has moved.
                if any(
                    read(other, tag)
                    not in ((raw,) if version == "latest" else (None, raw))
                    for other in targets
                ):
                    raise RuntimeError("Version changed before transfer")
                if read(name, version) != prior:
                    raise RuntimeError("Destination changed before transfer")
            else:
                cmd.append("--dest-tls-verify=false")
            subprocess.run(
                [*cmd, "oci-archive:" + str(path), "docker://" + name + ":" + version],
                check=True,
                timeout=150,
            )
            if read(name, version) != raw:
                raise RuntimeError("Registry readback mismatch")
    if any(read(n, v) != raw for n in targets for v in (tag, "latest")):
        raise RuntimeError("Final readback mismatch")


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--publish", action="store_true")
    group.add_argument("--preflight", action="store_true")
    args = parser.parse_args()
    if args.publish or args.preflight:
        check_main()
    path = Path(os.environ["RUNNER_TEMP"]) / "overlay.tar"
    digest = os.environ["INDEX_DIGEST"]
    raw = verify_archive(path, os.environ["ARCHIVE_SHA"], digest)
    transfer(
        path,
        raw,
        os.environ["TAG"],
        publish=args.publish or args.preflight,
        preflight=args.preflight,
    )
    print("Verified", digest)


if __name__ == "__main__":
    main()
