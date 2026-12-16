"""Transfer a qualified OCI graph under a cooperative lock, with no builder.

Only a trusted controller can supply the independent envelope pin, live
authority callback and pre-existing ledger reservation. The protected release
controller requires explicit enrollment. Retire writers outside this lock.
"""

import base64
import io
import json
import re
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

from aio_fleet.archive_audit import MAX_TAR
from aio_fleet.channel_lock import channel_lock
from aio_fleet.image_statements import LIMIT, statement_set
from aio_fleet.promotion import Hold, Skopeo, Target
from aio_fleet.public_release import DIGEST, decide
from aio_fleet.publisher_policy import destinations
from aio_fleet.qualified_transfer import INDEX, compare_blobs, digest, encode, hash_file
from aio_fleet.registry_transport import LOCAL as HOSTS
from aio_fleet.registry_transport import Transport
from aio_fleet.release_ledger import Ledger

MANIFEST = "application/vnd.oci.image.manifest.v1+json"
LOCAL = ("127.0.0.1:5111/factory/sealed", "127.0.0.1:5112/factory/sealed")


def retain(store, layout, expected):
    """Save all blob bytes from the collector's isolated combined OCI layout."""
    if not DIGEST.fullmatch(expected):
        raise Hold("Invalid index")
    source = layout / "blobs" / "sha256"
    if any(p.is_symlink() for p in (layout, source.parent, source)):
        raise Hold("Linked layout")
    size = None
    for path in source.iterdir():
        if (
            not re.fullmatch("[0-9a-f]{64}", path.name)
            or path.is_symlink()
            or not path.is_file()
        ):
            raise Hold("Unexpected object")
        key = "sha256:" + path.name
        length = path.stat().st_size
        if not 0 < length <= MAX_TAR:
            raise Hold("Oversized object")
        with path.open("rb") as f:
            store.ingest(f, key, length)
        if key == expected:
            size = length
    if not size or size > LIMIT:
        raise Hold("Missing or oversized index")
    return size


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise Hold("Duplicate metadata key")
    return result


def _graph(store, layout, app, revision, run, index, size, platforms):
    blobs = layout / "blobs" / "sha256"
    blobs.mkdir(parents=True)
    seen = {}

    def materialize(desc, maximum):
        key, n = desc["digest"], desc["size"]
        if (
            not DIGEST.fullmatch(key)
            or type(n) is not int
            or not 0 < n <= maximum
            or "urls" in desc
            or "artifactType" in desc
        ):
            raise Hold("Invalid local object")
        data = None
        if "data" in desc:
            data = base64.b64decode(desc["data"], validate=True)
            if len(data) != n or digest(data) != key:
                raise Hold("Invalid inline object")
        if key in seen:
            if seen[key] != n:
                raise Hold("Conflicting object sizes")
            return
        if len(seen) >= 1024:
            raise Hold("Too many objects")
        target = blobs / key[7:]
        with (
            io.BytesIO(data) if data is not None else store.open(key, n) as src,
            target.open("xb") as out,
        ):
            shutil.copyfileobj(src, out, 1024**2)
        if target.stat().st_size != n or hash_file(target) != key[7:]:
            raise Hold("Object changed during recovery")
        seen[key] = n

    def read(kind, key):
        if key not in seen or seen[key] > LIMIT:
            raise Hold("Missing or oversized metadata")
        return (blobs / key[7:]).read_bytes()

    def metadata(desc):
        materialize(desc, LIMIT)
        return json.loads(read("manifests", desc["digest"]), object_pairs_hook=_unique)

    root = {
        "mediaType": INDEX,
        "digest": index,
        "size": size,
        "annotations": {"org.opencontainers.image.ref.name": "sealed"},
    }
    doc = metadata(root)
    if (
        doc["mediaType"] != INDEX
        or len(doc["manifests"]) != 2 * len(platforms)
        or "subject" in doc
    ):
        raise Hold("Unexpected index structure")
    runtime = {
        item["digest"]: item["size"]
        for item in doc["manifests"]
        if item["platform"]["os"] == "linux"
    }
    for item in doc["manifests"]:
        if item["mediaType"] != MANIFEST:
            raise Hold("Unexpected manifest type")
        image = metadata(item)
        if (
            image["schemaVersion"] != 2
            or image["mediaType"] != MANIFEST
            or not image["layers"]
        ):
            raise Hold("Invalid manifest")
        if "artifactType" in image or "subject" in image:
            # OCI 1.1 BuildKit attestations also point at the runtime as a subject.
            key = item["annotations"]["vnd.docker.reference.digest"]
            if (
                item["platform"]["os"] != "unknown"
                or image["artifactType"]
                != "application/vnd.docker.attestation.manifest.v1+json"
                or key not in runtime
                or image["subject"]
                != {"mediaType": MANIFEST, "digest": key, "size": runtime[key]}
            ):
                raise Hold("Unexpected attestation subject")
        cfg = metadata(image["config"])
        point = item["platform"]
        if point["os"] != "unknown" and (cfg["os"], cfg["architecture"]) != (
            point["os"],
            point["architecture"],
        ):
            raise Hold("Wrong image architecture")
        for layer in image["layers"]:
            materialize(layer, MAX_TAR)
    facts = statement_set(app, revision, index, platforms, read)
    if not all(row["fleet_run"] == run for row in facts.values()):
        raise Hold("Different build run")
    (layout / "oci-layout").write_bytes(encode({"imageLayoutVersion": "1.0.0"}))
    (layout / "index.json").write_bytes(
        encode({"schemaVersion": 2, "manifests": [root]})
    )
    return read("manifests", index), len(seen)


@contextmanager
def recover(store, app, revision, run, index, size, platforms):
    """Recover only reachable, verified bytes into a fresh private directory."""
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory)
        try:
            raw, count = _graph(store, path, app, revision, run, index, size, platforms)
        except (KeyError, ValueError, TypeError, AttributeError, OSError) as exc:
            raise Hold("Invalid retained image") from exc
        yield path, raw, count


class _Transfer(Skopeo):
    """Only an already validated local index may be copied to the two named destinations."""

    def __init__(self, layout, raw, targets, version, guard, rehearsal):
        if rehearsal is not True:
            raise Hold("Skopeo adapter is restricted to loopback")
        super().__init__(rehearsal)
        self.layout, self.raw, self.guard = layout, raw, guard
        self.source = "retained@" + digest(raw)
        self.allowed = {
            t.repository + ":" + tag: t.repository
            for t in targets
            for tag in (version, "latest")
        }
        self.checked = set()

    def read(self, ref):
        if ref == self.source:
            return self.raw
        if ref not in self.allowed:
            raise Hold("Unexpected read destination")
        result = super().read(ref)
        repo = self.allowed[ref]
        if result == self.raw and repo not in self.checked:
            with tempfile.TemporaryDirectory() as directory:
                self._copy(
                    "docker://" + repo + "@" + digest(result),
                    "oci:" + directory + ":readback",
                    self.option(repo, "src-"),
                )
                compare_blobs(self.layout, Path(directory))
            self.checked.add(repo)
        return result

    def _copy(self, src, dst, options):
        if not self.guard():
            raise Hold("Transfer authorization changed")
        result = subprocess.run(
            ["skopeo", "copy", "--all", "--preserve-digests", *options, src, dst],
            timeout=1200,
            check=False,
            capture_output=True,
        )
        if result.returncode:
            raise Hold("Transfer incomplete. Verify both registries before retrying.")

    def copy(self, source, destination):
        if source != self.source or destination not in self.allowed:
            raise Hold("Unapproved transfer")
        self.checked.discard(self.allowed[destination])
        self._copy(
            "oci:" + str(self.layout) + ":sealed",
            "docker://" + destination,
            self.option(destination, "dest-"),
        )


def distribute(
    repo, store, lock_root, pin, authority, *, rehearsal=True, owner=None, grants=None
):
    """Revalidate a separately approved receipt on every retry. Never close the ledger here."""
    if type(rehearsal) is not bool or not callable(authority):
        raise Hold("Explicit channel authority required")
    if not rehearsal and (owner is None or grants is None or grants.app != repo.name):
        raise Hold("Protected owner and registry grants required")
    if rehearsal and grants is not None:
        raise Hold("Rehearsal must not receive credentials")
    if owner is not None and owner.ledger.repo != repo:
        raise Hold("Unexpected channel owner")
    with channel_lock(lock_root, repo.name) as held:
        if (
            not isinstance(pin, tuple)
            or len(pin) != 2
            or type(pin[1]) is not int
            or not 0 < pin[1] <= LIMIT
        ):
            raise Hold("Envelope too large")
        with store.open(*pin) as stream:
            try:
                raw = stream.read()
                document = json.loads(raw, object_pairs_hook=_unique)
                if (
                    not isinstance(document, dict)
                    or set(document)
                    != {
                        "reservation",
                        "scope",
                        "repo",
                        "qualification",
                        "build_run",
                        "index",
                        "size",
                        "previous",
                    }
                    or encode(document) != raw
                    or not isinstance(document["reservation"], str)
                    or not isinstance(document["qualification"], dict)
                    or not isinstance(document["previous"], dict)
                    or set(document["previous"]) != {"dockerhub", "ghcr"}
                    or not all(
                        isinstance(x, str) and DIGEST.fullmatch(x)
                        for x in document["previous"].values()
                    )
                ):
                    raise Hold("Malformed release envelope")
            except (ValueError, TypeError, RecursionError) as exc:
                raise Hold("Malformed release envelope") from exc
        key = document["reservation"]
        scope = "rehearsal" if rehearsal else "production"
        if (
            document["scope"] != scope
            or document["repo"] != repo.github_repo
            or not re.fullmatch("[0-9a-f]{64}", key)
        ):
            raise Hold("Unapproved envelope scope")
        binding = f"{scope}-{repo.name}-{key}"

        def guard():
            return (
                held()
                and store.resolve(binding) == pin
                and (owner is None or owner.approves(repo.name, key, pin))
                and authority(repo.name, key, pin) is True
                and held()
            )

        state = document["qualification"]
        if not guard() or decide(repo, state).action != "stage_dockerhub":
            raise Hold("Unapproved qualification")
        ledger = owner.ledger if owner is not None else Ledger(repo)
        local = (
            LOCAL if owner is None else tuple(h + "/factory/approved" for h in HOSTS)
        )
        ledger._active(key, state)
        targets = [
            Target(name, ref, document["previous"][name])
            for name, ref in zip(
                ("dockerhub", "ghcr"),
                local if rehearsal else destinations(repo.name),
                strict=True,
            )
        ]
        with recover(
            store,
            repo.name,
            state["main_sha"],
            document["build_run"],
            document["index"],
            document["size"],
            state["candidate"],
        ) as (layout, raw, _):
            if owner is None:
                adapter = _Transfer(
                    layout, raw, targets, state["version"], guard, rehearsal
                )
            else:
                adapter = Transport(
                    layout, raw, targets, state, guard, grants, rehearsal=rehearsal
                )
            result = ledger.distribute(
                key,
                state,
                adapter.source,
                digest(raw),
                targets,
                adapter,
                guard,
                full_tags=owner is not None,
            )
            if not guard() or len(adapter.checked) != 2:
                raise Hold("Missing final readback or authority")
            return result
