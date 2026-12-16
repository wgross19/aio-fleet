"""Non-rebuilding distribution of a qualified immutable image under an external channel lock.

Callers supply a trusted receipt collector and compare-and-swap checkpoint.
No workflow in this module grants production access.
"""

import hashlib
import json
import subprocess
from dataclasses import dataclass

from aio_fleet.public_release import DIGEST, SHA, VERSION, decide
from aio_fleet.publisher_policy import APPS, destinations


class Hold(RuntimeError):
    """Retain the current checkpoint. Re-read actual registry state before retrying."""


@dataclass(frozen=True)
class Target:
    registry: str
    repository: str
    previous: str


def verify(raw, expected_digest, expected_platforms):
    if not raw or not DIGEST.fullmatch(expected_digest):
        raise Hold("Missing manifest")
    actual = "sha256:" + hashlib.sha256(raw).hexdigest()
    if actual != expected_digest:
        raise Hold("Manifest bytes differ")
    index = json.loads(raw)
    if index.get("schemaVersion") != 2:
        raise Hold("Unsupported image format")
    seen = {}
    for item in index.get("manifests", []):
        platform = item.get("platform", {})
        key = f"{platform.get('os')}/{platform.get('architecture')}"
        if (
            key == "unknown/unknown"
            and item.get("annotations", {}).get("vnd.docker.reference.type")
            == "attestation-manifest"
        ):
            continue
        if key in seen or not DIGEST.fullmatch(item.get("digest", "")):
            raise Hold("Invalid platform descriptor")
        seen[key] = item["digest"]
    if not seen or seen != expected_platforms:
        raise Hold("Unqualified image platforms")
    return actual


class Skopeo:
    """Only local rehearsal registries may use plain HTTP."""

    def __init__(self, rehearsal=False):
        self.rehearsal = rehearsal

    def option(self, ref, prefix=""):
        if not self.rehearsal:
            return []
        if ref.split("/")[0] not in ("127.0.0.1:5111", "127.0.0.1:5112"):
            raise Hold("Nonlocal rehearsal destination")
        return [f"--{prefix}tls-verify=false"]

    def read(self, ref):
        result = subprocess.run(
            ["skopeo", "inspect", "--raw", *self.option(ref), "docker://" + ref],
            timeout=90,
            check=False,
            capture_output=True,
        )
        if result.returncode:
            if (
                b"manifest unknown" in result.stderr.lower()
                or b"manifest_unknown" in result.stderr.lower()
            ):
                return None
            raise Hold("Unable to verify registry state")
        return result.stdout

    def copy(self, source, destination):
        result = subprocess.run(
            [
                "skopeo",
                "copy",
                "--all",
                "--preserve-digests",
                *self.option(source, "src-"),
                *self.option(destination, "dest-"),
                "docker://" + source,
                "docker://" + destination,
            ],
            timeout=1200,
            check=False,
            capture_output=True,
        )
        if result.returncode:
            raise Hold("Copy incomplete. Read back before retrying.")


def immutable_tags(state):
    """Match the three non-floating tags of the public AIO release contract."""
    version = state["version"]
    sha = state["main_sha"]
    if not VERSION.fullmatch(version) or not SHA.fullmatch(sha) or len(version) > 128:
        raise Hold("Invalid release tags")
    return version, "sha-" + sha, version.rpartition("-aio.")[0]


def reconcile(
    repo,
    state,
    source,
    digest,
    targets,
    registry,
    guard,
    checkpoint,
    *,
    full_tags=False,
):
    """Idempotent across process death, partial copies and lost success responses."""
    if not source.endswith("@" + digest) or not DIGEST.fullmatch(digest):
        raise Hold("Source must be immutable")
    if [t.registry for t in targets] != ["dockerhub", "ghcr"] or targets[
        0
    ].repository == targets[1].repository:
        raise Hold("Both registry destinations required")
    if any(not DIGEST.fullmatch(t.previous) for t in targets):
        raise Hold("A last-known-good digest is required at each destination")
    if not registry.rehearsal and (
        repo.name not in APPS
        or tuple(t.repository for t in targets) != destinations(repo.name)
        or targets[0].repository != repo.image_name
        or targets[1].repository != "ghcr.io/" + repo.github_repo
    ):
        raise Hold("Unexpected public repositories")
    # Re-evaluate eligibility independently of caller-supplied distribution results.
    inputs = {
        k: v
        for k, v in state.items()
        if k not in ("dockerhub", "ghcr", "stable_tags", "delivered_key")
    }
    if decide(repo, inputs).action != "stage_dockerhub":
        raise Hold("Qualification incomplete")
    platforms = inputs["candidate"]
    tags = (
        immutable_tags(inputs)
        if full_tags or not registry.rehearsal
        else (inputs["version"],)
    )
    if not guard():
        raise Hold("Channel lock, source or release evidence changed")
    verify(registry.read(source), digest, platforms)

    def observed(ref):
        raw = registry.read(ref)
        return "sha256:" + hashlib.sha256(raw).hexdigest() if raw else None

    def preflight():
        if not guard():
            raise Hold("Channel lock, source or release evidence changed")
        for target in targets:
            if observed(target.repository + ":latest") not in {target.previous, digest}:
                raise Hold("Unexpected stable movement")
            if any(
                observed(target.repository + ":" + tag) not in {None, digest}
                for tag in tags
            ):
                raise Hold("Existing version conflicts with candidate")

    for tag in (*tags, "latest"):
        preflight()
        for target in targets:
            dest = target.repository + ":" + tag
            if observed(dest) != digest:
                preflight()
                if tag == "latest":
                    for staged in targets:
                        for immutable in tags:
                            verify(
                                registry.read(staged.repository + ":" + immutable),
                                digest,
                                platforms,
                            )
                if not guard():
                    raise Hold("Channel lock, source or release evidence changed")
                registry.copy(source, dest)
            verify(registry.read(dest), digest, platforms)
            checkpoint(target.registry, tag, digest)
    for target in targets:
        for tag in (*tags, "latest"):
            verify(registry.read(target.repository + ":" + tag), digest, platforms)
    if not guard():
        raise Hold("Channel lock, source or release evidence changed")
    return {target.registry: dict(platforms) for target in targets}
