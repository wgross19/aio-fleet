"""Create-only, content-addressed S3 escrow and version-specific full recovery.

Only the protected ingest job may append. Registry workers read from primary.
The independent restore job reads only the replica. Object keys and destinations
are derived here. The CLI gets an isolated environment and no registry secrets.
"""

import argparse
import base64
import json
import os
import re
import subprocess
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from aio_fleet import previous_image
from aio_fleet.archive_audit import MAX_TAR
from aio_fleet.archive_stack import PREFIX, REPLICATOR, role_name, validate
from aio_fleet.evidence_store import EvidenceStore, _canonical
from aio_fleet.field_evidence import verify_retained
from aio_fleet.manifest import load_manifest
from aio_fleet.promotion import Hold
from aio_fleet.public_release import DIGEST, decide
from aio_fleet.publisher_policy import APPS
from aio_fleet.qualified_transfer import digest
from aio_fleet.sealed_transfer import _graph, _unique, recover

LIMIT = 512 * 1024
MAX_BUNDLE = 24 * 1024**3


def command(region, service, operation, *args, output=None, creating=False):
    """Use only the explicitly assumed session. Never log service bodies or keys."""
    session = {
        k: os.environ[k]
        for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN")
    }
    if not all(session.values()):
        raise Hold("A temporary archive session is required")
    env = {
        **session,
        "PATH": os.environ["PATH"],
        "AWS_REGION": region,
        "AWS_DEFAULT_REGION": region,
        "AWS_CONFIG_FILE": os.devnull,
        "AWS_SHARED_CREDENTIALS_FILE": os.devnull,
        "AWS_EC2_METADATA_DISABLED": "true",
        "AWS_IGNORE_CONFIGURED_ENDPOINT_URLS": "true",
        "AWS_MAX_ATTEMPTS": "3",
        "AWS_PAGER": "",
        "AWS_CLI_AUTO_PROMPT": "off",
    }
    result = subprocess.run(
        [
            "aws",
            service,
            operation,
            "--region",
            region,
            "--output",
            "json",
            *args,
            *([str(output)] if output else []),
        ],
        capture_output=True,
        env=env,
        timeout=900,
        check=False,
    )
    if result.returncode:
        # A retry of exactly these bytes is safe only after verifying the
        # already locked version. Any ambiguous network failure stops here.
        if creating and b"(PreconditionFailed)" in result.stderr:
            return None
        raise Hold(f"Archive operation failed: {operation}")
    return json.loads(result.stdout, object_pairs_hook=_unique)


def _pin(pair, maximum=MAX_TAR):
    if (
        not isinstance(pair, (list, tuple))
        or len(pair) != 2
        or not isinstance(pair[0], str)
        or not DIGEST.fullmatch(pair[0])
        or type(pair[1]) is not int
        or not 0 < pair[1] <= maximum
    ):
        raise Hold("Invalid archive object")
    return tuple(pair)


def _route(app, key):
    if (
        app not in APPS
        or not isinstance(key, str)
        or not re.fullmatch("[a-f0-9]{64}", key)
    ):
        raise Hold("Invalid archive reservation")
    return f"{PREFIX}{app}/{key}/"


def _checksum(pin):
    return base64.b64encode(bytes.fromhex(_pin(pin)[0][7:])).decode()


class Vault:
    def __init__(self, config, fingerprint, purpose, session, *, call=command):
        self.policy = validate(config)
        if self.policy != fingerprint or not re.fullmatch(
            r"fleet-[1-9][0-9]*-[1-9][0-9]*", session
        ):
            raise Hold("Archive policy or session changed")
        self.purpose = purpose
        self.minimum = config["min_remaining_days"]
        self.destination = cfg = config[
            "backup" if purpose in ("restore", "rescue") else "primary"
        ].copy()
        self._call = call
        self.base = (
            "--bucket",
            cfg["bucket"],
            "--expected-bucket-owner",
            cfg["account"],
        )
        identity = call(cfg["region"], "sts", "get-caller-identity")
        expected = (
            f"arn:aws:sts::{cfg['account']}:assumed-role/{role_name(purpose)}/{session}"
        )
        if identity["Account"] != cfg["account"] or identity["Arn"] != expected:
            raise Hold("Unexpected archive account, principal or session")
        self.protections(config)

    def _s3(self, operation, *args, **kwargs):
        return self._call(
            self.destination["region"], "s3api", operation, *self.base, *args, **kwargs
        )

    def protections(self, config):
        lock = self._s3("get-object-lock-configuration")["ObjectLockConfiguration"]
        public = self._s3("get-public-access-block")["PublicAccessBlockConfiguration"]
        owner = self._s3("get-bucket-ownership-controls")["OwnershipControls"]["Rules"]
        if (
            validate(config) != self.policy
            or self._s3("get-bucket-versioning")["Status"] != "Enabled"
            or lock["ObjectLockEnabled"] != "Enabled"
            or lock["Rule"]["DefaultRetention"]
            != {"Mode": "COMPLIANCE", "Days": config["retention_days"]}
            or owner != [{"ObjectOwnership": "BucketOwnerEnforced"}]
            or any(
                public.get(k) is not True
                for k in (
                    "BlockPublicAcls",
                    "BlockPublicPolicy",
                    "IgnorePublicAcls",
                    "RestrictPublicBuckets",
                )
            )
        ):
            raise Hold("Versioning, retention, ownership or public access changed")
        if self.purpose not in ("restore", "rescue"):
            replication = self._s3("get-bucket-replication")["ReplicationConfiguration"]
            (rule,) = replication["Rules"]
            if (
                replication["Role"]
                != f"arn:aws:iam::{self.destination['account']}:role/{REPLICATOR}"
                or rule["Status"] != "Enabled"
                or rule["Filter"] != {"Prefix": PREFIX}
                or rule["DeleteMarkerReplication"]["Status"] != "Disabled"
                or rule["Destination"]["Bucket"]
                != "arn:aws:s3:::" + config["backup"]["bucket"]
            ):
                raise Hold("Replication no longer targets the reviewed backup")

    def _check(self, info, pin, expected=None):
        version = info["VersionId"]
        deadline = datetime.fromisoformat(info["ObjectLockRetainUntilDate"])
        valid = {
            "restore": {"REPLICA"},
            "rescue": {"REPLICA"},
            "read": {"COMPLETE", "COMPLETED"},
            "ingest": {"PENDING", "COMPLETE", "COMPLETED"},
        }[self.purpose]
        if (
            not isinstance(version, str)
            or not re.fullmatch("[A-Za-z0-9._~+/=-]{1,1024}", version)
            or version == "null"
            or (expected is not None and version != expected)
            or info.get("DeleteMarker")
            or info["ContentLength"] != pin[1]
            or info["ChecksumSHA256"] != _checksum(pin)
            or info["ServerSideEncryption"] != "AES256"
            or info["ObjectLockMode"] != "COMPLIANCE"
            or not deadline.tzinfo
            or (
                self.purpose != "rescue"
                and deadline < datetime.now(UTC) + timedelta(days=self.minimum)
            )
            or info.get("ReplicationStatus") not in valid
        ):
            raise Hold(
                "Missing or changed locked version, checksum, replication or retention"
            )
        return version

    def _head(self, key, pin):
        return self._check(
            self._s3("head-object", "--key", key, "--checksum-mode", "ENABLED"), pin
        )

    def append(self, store, app, key, pin):
        return self._append(store, _route(app, key) + _pin(pin)[0][7:], pin)

    def _append(self, store, ref, pin):
        self._check_ref(ref, pin)
        if self.purpose != "ingest":
            raise Hold("This archive session is read-only")
        path = store.verify(*pin)
        response = self._s3(
            "put-object",
            "--key",
            ref,
            "--body",
            str(path),
            "--content-length",
            str(pin[1]),
            "--checksum-sha256",
            _checksum(pin),
            "--server-side-encryption",
            "AES256",
            "--if-none-match",
            "*",
            creating=True,
        )
        version = self._head(ref, pin)
        if response is not None and (
            response["VersionId"] != version
            or response["ChecksumSHA256"] != _checksum(pin)
        ):
            raise Hold("Ambiguous create acknowledgement")
        return version

    def fetch(self, store, app, key, pin):
        return self._fetch(store, _route(app, key) + _pin(pin)[0][7:], pin)

    def _fetch(self, store, ref, pin):
        self._check_ref(ref, pin)
        version = self._head(ref, pin)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "data"
            info = self._s3(
                "get-object",
                "--key",
                ref,
                "--version-id",
                version,
                "--checksum-mode",
                "ENABLED",
                output=path,
            )
            self._check(info, pin, version)
            if path.is_symlink() or not path.is_file() or path.stat().st_size != pin[1]:
                raise Hold("Incomplete object")
            with path.open("rb") as stream:
                store.ingest(stream, *pin)
        return version

    @staticmethod
    def _check_ref(ref, pin):
        names = "|".join((*APPS, "drills"))
        if not re.fullmatch(
            re.escape(PREFIX) + "(?:" + names + ")/[a-f0-9]{64}/" + _pin(pin)[0][7:],
            ref,
        ):
            raise Hold("Unexpected archive object path")


def _document(store, pin, limit=LIMIT):
    with store.open(*_pin(pin, limit)) as stream:
        raw = stream.read()
    result = json.loads(raw, object_pairs_hook=_unique)
    if _canonical(result) != raw:
        raise Hold("Expected canonical archive metadata")
    return result


def _check_inventory(data, repo, key, policy):
    _route(repo.name, key)
    if (
        set(data)
        != {"format", "repo", "reservation", "policy", "envelope", "proof", "objects"}
        or data["format"] != "fleet-archive-v2"
        or data["repo"] != repo.github_repo
        or data["reservation"] != key
        or data["policy"] != policy
        or not isinstance(data["objects"], list)
        or not 1 <= len(data["objects"]) <= 2200
    ):
        raise Hold("Inventory is for another release, policy or schema")
    pins = [_pin(x) for x in data["objects"]]
    if (
        pins != sorted(pins)
        or len({p[0] for p in pins}) != len(pins)
        or sum(n for _, n in pins) > MAX_BUNDLE
        or _pin(data["proof"], LIMIT) not in pins
        or _pin(data["envelope"], LIMIT) not in pins
    ):
        raise Hold("Duplicate, oversized or incomplete inventory")
    return pins


def verify_bundle(store, repo, key, data, policy):
    """Verify the graph and every retained artifact independently of S3 metadata."""
    pins = _check_inventory(data, repo, key, policy)
    for pin in pins:
        store.verify(*pin)
    envelope = _document(store, data["envelope"])
    proof = _document(store, data["proof"])
    state = envelope["qualification"]
    if (
        envelope["reservation"] != key
        or envelope["scope"] != "production"
        or envelope["repo"] != repo.github_repo
        or decide(repo, state).action != "stage_dockerhub"
        or proof["reservation"] != key
        or proof["repo"] != repo.github_repo
        or proof["index"] != envelope["index"]
        or proof["build_run"] != envelope["build_run"]
        or not proof["artifacts"]
    ):
        raise Hold("Archive proof or qualification mismatch")
    expected = {_pin(data["envelope"]), _pin(data["proof"])}
    expected.update(previous_image.from_bundle(store, envelope, proof, pins))
    expected.update(_pin(pair) for pair in proof["artifacts"].values())
    with recover(
        store,
        repo.name,
        state["main_sha"],
        envelope["build_run"],
        envelope["index"],
        envelope["size"],
        state["candidate"],
    ) as (layout, _, _):
        expected.update(
            ("sha256:" + p.name, p.stat().st_size)
            for p in (layout / "blobs/sha256").iterdir()
        )
    if sorted(expected) != pins:
        raise Hold("Inventory does not match the exact release contents")
    return envelope, proof


def save(vault, store, repo, key, envelope, proof, pins):
    data = {
        "format": "fleet-archive-v2",
        "repo": repo.github_repo,
        "reservation": key,
        "policy": vault.policy,
        "envelope": list(envelope),
        "proof": list(proof),
        "objects": [
            list(pair) for pair in sorted({_pin(p) for p in [envelope, proof, *pins]})
        ],
    }
    verify_bundle(store, repo, key, data, vault.policy)
    root = _pin(store.receipt(data), LIMIT)
    for pin in data["objects"]:
        vault.append(store, repo.name, key, pin)
    # A failed upload cannot issue a receipt. Retry the identical inventory.
    vault.append(store, repo.name, key, root)
    return root


def restore(vault, store, repo, key, root):
    """Pinned by an independently verified workflow observation or the ledger."""
    if vault.purpose not in ("read", "restore", "rescue"):
        raise Hold("Require a separate archive reader")
    versions = {}

    def get(pin):
        versions[pin[0]] = vault.fetch(store, repo.name, key, pin)

    get(_pin(root, LIMIT))
    data = _document(store, root)
    for pin in _check_inventory(data, repo, key, vault.policy):
        get(pin)
    envelope, proof = verify_bundle(store, repo, key, data, vault.policy)
    purpose = {"rescue": "rescue", "restore": "replica", "read": "production"}[
        vault.purpose
    ]
    store.bind(f"{purpose}-{repo.name}-{key}", *data["envelope"])
    return (
        {
            "inventory": list(root),
            "envelope": data["envelope"],
            "proof": data["proof"],
            "policy": vault.policy,
            "objects": len(versions),
            "origin": vault.purpose,
            "versions": digest(_canonical(versions)),
        },
        envelope,
        proof,
    )


def export_rescue(store, repo, key, receipt, versions, attestor):
    """Recreate both OCI layouts without cloud access, Docker or publication."""
    if (
        receipt["origin"] != "rescue"
        or not DIGEST.fullmatch(versions)
        or receipt["versions"] != versions
        or store.resolve(f"rescue-{repo.name}-{key}") != tuple(receipt["envelope"])
    ):
        raise Hold("Expected separately restored replica versions")
    data = _document(store, receipt["inventory"])
    envelope, proof = verify_bundle(store, repo, key, data, receipt["policy"])
    if (
        data["envelope"] != receipt["envelope"]
        or data["proof"] != receipt["proof"]
        or receipt["objects"] != len(data["objects"]) + 1
    ):
        raise Hold("Unexpected rescue inventory")
    verified = verify_retained(store, repo, envelope, proof, attestor)
    out = store.root / "images"
    if out.exists() or out.is_symlink():
        raise Hold("Use a fresh private rescue directory")
    state = envelope["qualification"]
    with tempfile.TemporaryDirectory(dir=store.root) as tmp:
        stage = Path(tmp) / "verified"
        stage.mkdir(mode=0o700)
        _, count = _graph(
            store,
            stage / "candidate",
            repo.name,
            state["main_sha"],
            envelope["build_run"],
            envelope["index"],
            envelope["size"],
            state["candidate"],
        )
        old = previous_image.from_bundle(
            store, envelope, proof, data["objects"], output=stage / "previous"
        )
        # Expose both layouts together, only after independent re-validation.
        stage.rename(out)
    return {
        "candidate": [envelope["index"], count],
        "previous": [envelope["previous"]["dockerhub"], len(old)],
        "qualification": verified,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Read the backup with an independent AWS recovery session. Never publish."
    )
    parser.add_argument("config", type=Path)
    parser.add_argument("policy")
    parser.add_argument("session")
    parser.add_argument("app", choices=APPS)
    parser.add_argument("reservation")
    parser.add_argument("inventory")
    parser.add_argument("size", type=int)
    parser.add_argument("out", type=Path)
    parser.add_argument(
        "--attestor",
        type=Path,
        help="Independently pinned Ed25519 public key without a comment",
    )
    parser.add_argument(
        "--export-images",
        metavar="REPLICA_VERSIONS",
        help="Expected backup version hash from the independent custody receipt",
    )
    args = parser.parse_args()
    if (args.attestor is None) != (args.export_images is None):
        parser.error("Use --attestor together with --export-images")
    role = Vault(
        json.loads(args.config.read_text(), object_pairs_hook=_unique),
        args.policy,
        "rescue",
        args.session,
    )
    store = EvidenceStore(args.out)
    repo = load_manifest(Path("fleet.yml")).repo(args.app)
    receipt, _, _ = restore(
        role,
        store,
        repo,
        args.reservation,
        (args.inventory, args.size),
    )
    if args.export_images:
        receipt["images"] = export_rescue(
            store,
            repo,
            args.reservation,
            receipt,
            args.export_images,
            args.attestor.read_text().strip(),
        )
    print(json.dumps(receipt, indent=2))
