"""The service double keeps independent account maps and validates each CLI request."""

import base64
import hashlib
import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_public_release import complete
from test_sealed_transfer import APP, PLATFORM, build

from aio_fleet import archive_stack as stack
from aio_fleet import locked_archive as cloud
from aio_fleet.evidence_store import EvidenceStore, _canonical
from aio_fleet.promotion import Hold
from aio_fleet.qualified_transfer import digest

CONFIG = json.loads(
    (Path(__file__).resolve().parents[1] / "infra/archive/example.json").read_text()
)
POLICY = stack.validate(CONFIG)
KEY = "1" * 64


class Service:
    def __init__(self, purpose="ingest", fault=""):
        self.purpose = purpose
        self.cfg = CONFIG["backup" if purpose in ("restore", "rescue") else "primary"]
        self.fault = fault
        self.items = {}
        self.uploads = []
        self.reads = []
        self.fail_after = None

    def open(self):
        return cloud.Vault(CONFIG, POLICY, self.purpose, "fleet-42-1", call=self.invoke)

    def invoke(self, region, service, op, *args, output=None, creating=False):
        assert region == self.cfg["region"]
        if service == "sts":
            assert op == "get-caller-identity"
            account = self.cfg["account"]
            role = stack.role_name(self.purpose) if self.fault != "role" else "wrong"
            return {
                "Account": account,
                "Arn": f"arn:aws:sts::{account}:assumed-role/{role}/fleet-42-1",
            }
        assert service == "s3api" and len(args) % 2 == 0
        args = dict(zip(args[::2], args[1::2], strict=True))
        assert args.pop("--expected-bucket-owner") == self.cfg["account"]
        assert args.pop("--bucket") == self.cfg["bucket"]
        policy = stack.render(CONFIG, "primary")["Resources"]["Archive"]["Properties"]
        if op == "get-object-lock-configuration":
            doc = policy["ObjectLockConfiguration"]
            if self.fault == "lock":
                doc["Rule"]["DefaultRetention"]["Mode"] = "GOVERNANCE"
            return {"ObjectLockConfiguration": doc}
        if op == "get-bucket-ownership-controls":
            return {
                "OwnershipControls": {
                    "Rules": []
                    if self.fault == "acl"
                    else policy["OwnershipControls"]["Rules"]
                }
            }
        if op == "get-public-access-block":
            return {
                "PublicAccessBlockConfiguration": {}
                if self.fault == "public"
                else policy["PublicAccessBlockConfiguration"]
            }
        if op == "get-bucket-versioning":
            return {"Status": "Suspended" if self.fault == "off" else "Enabled"}
        if op == "get-bucket-replication":
            assert self.purpose != "restore"
            doc = policy["ReplicationConfiguration"]
            doc["Role"] = "arn:aws:iam::111111111111:role/" + stack.REPLICATOR
            if self.fault == "mirror":
                doc["Rules"][0]["Destination"]["Bucket"] = "wrong"
            if self.fault == "deletes":
                doc["Rules"][0]["DeleteMarkerReplication"]["Status"] = "Enabled"
            return {"ReplicationConfiguration": doc}
        key = args["--key"]
        assert key.startswith(getattr(self, "prefix", f"fleet/v1/{APP}/{KEY}/"))
        if op == "put-object":
            assert self.purpose == "ingest" and creating
            assert (
                args["--if-none-match"] == "*"
                and args["--server-side-encryption"] == "AES256"
            )
            content = Path(args["--body"]).read_bytes()
            assert str(len(content)) == args["--content-length"]
            assert hashlib.sha256(content).hexdigest() == key.rsplit("/", 1)[1]
            if key in self.items:
                return None
            self.uploads.append(key)
            self.items[key] = content
            if self.fail_after == len(self.uploads):
                raise Hold("lost acknowledgement")
        data = self.items[key]
        version = "unique." + key.rsplit("/", 1)[1]
        result = {
            "ChecksumSHA256": base64.b64encode(hashlib.sha256(data).digest()).decode(),
            "ContentLength": len(data),
            "ObjectLockMode": "COMPLIANCE",
            "ServerSideEncryption": "AES256",
            "ObjectLockRetainUntilDate": (
                datetime.now(UTC) + timedelta(days=120)
            ).isoformat(),
            "VersionId": version,
            "ReplicationStatus": {
                "ingest": "PENDING",
                "read": "COMPLETED",
                "restore": "REPLICA",
                "rescue": "REPLICA",
            }[self.purpose],
        }
        if op == "put-object":
            assert result["ChecksumSHA256"] == args["--checksum-sha256"]
            if self.fault == "reply":
                result["VersionId"] = "different"
            return result
        assert args["--checksum-mode"] == "ENABLED"
        if op == "get-object":
            assert args["--version-id"] == version
            self.reads.append(key)
            output.write_bytes(b"x" * len(data) if self.fault == "bytes" else data)
            if self.fault == "race":
                result["VersionId"] = "new"
        else:
            assert op == "head-object"
        if self.fault == "expiring":
            result["ObjectLockRetainUntilDate"] = (
                datetime.now(UTC) + timedelta(days=89)
            ).isoformat()
        if self.fault == "mismatch":
            result["ChecksumSHA256"] = "wrong"
        if self.fault == "short":
            result["ContentLength"] += 1
        if self.fault == "null":
            result["VersionId"] = "null"
        if self.fault == "retention":
            result["ObjectLockMode"] = "GOVERNANCE"
        if self.fault == "replication":
            result["ReplicationStatus"] = (
                "PENDING" if self.purpose != "ingest" else "FAILED"
            )
        if self.fault == "encryption":
            result["ServerSideEncryption"] = "aws:kms"
        if self.fault == "marker":
            result["DeleteMarker"] = True
        return result


def bundle(tmp_path):
    repo, state = complete(APP)
    store = EvidenceStore(tmp_path / "staging")
    _, _, _, run, index, size, platforms = build(store)
    _, _, _, _, prior, _, history = build(store, "old")
    state["candidate"] = platforms
    state["receipts"][PLATFORM]["digest"] = platforms[PLATFORM]
    for k in (
        "stable_tags",
        "dockerhub",
        "ghcr",
        "published_smoke",
        "github_release",
        "catalog_merge",
        "ca_feed",
    ):
        state.pop(k)
    envelope = store.receipt(
        {
            "repo": repo.github_repo,
            "reservation": KEY,
            "build_run": run,
            "scope": "production",
            "qualification": state,
            "index": index,
            "size": size,
            "previous": dict.fromkeys(("dockerhub", "ghcr"), prior),
        }
    )
    source = {
        "indexes": {
            "latest": prior,
            "v1.1.1-aio.1": prior,
            "v1.1.0-aio.1": "sha256:" + "8" * 64,
        },
        "previous": dict.fromkeys(("dockerhub", "ghcr"), prior),
        "history": {
            "v1.1.1-aio.1": history,
            "v1.1.0-aio.1": {PLATFORM: "sha256:" + "7" * 64},
        },
    }
    proof = store.receipt(
        {
            "repo": repo.github_repo,
            "reservation": KEY,
            "build_run": run,
            "index": index,
            "artifacts": {"test": list(store.receipt({"pinned": "archive"}))},
            "approved_source": source,
            "attestation": {
                "document": {
                    "origin": digest(_canonical(source)),
                    "platforms": {
                        PLATFORM: {
                            "upgrades": {
                                "v1.1.1-aio.1": {"from": history[PLATFORM]},
                                "v1.1.0-aio.1": {"from": "sha256:" + "7" * 64},
                            }
                        }
                    },
                }
            },
        }
    )
    objects = [
        ("sha256:" + p.name, p.stat().st_size)
        for p in (store.root / "objects").iterdir()
    ]
    return store, repo, KEY, envelope, proof, objects


def test_write_once_and_full_backup_restore_after_lost_ack(tmp_path):
    args = bundle(tmp_path)
    primary = Service()
    vault = primary.open()
    primary.fail_after = 3
    with pytest.raises(Hold, match="lost"):
        cloud.save(vault, *args)
    assert len(primary.items) == 3
    pin = cloud.save(vault, *args)
    assert pin == cloud.save(vault, *args)
    assert len(primary.items) == len(args[-1]) + 1 == len(primary.uploads)
    assert primary.uploads[-1].endswith(pin[0][7:])
    copy = Service("restore")
    copy.items = deepcopy(primary.items)
    read = Service("read")
    read.items = deepcopy(primary.items)
    primary.items.clear()
    for backend in (copy, read):
        fresh = EvidenceStore(tmp_path / backend.purpose)
        receipt, doc, proof = cloud.restore(backend.open(), fresh, args[1], KEY, pin)
        assert receipt["objects"] == len(backend.reads) == len(backend.items)
        assert receipt["origin"] == backend.purpose
        assert doc["index"] == proof["index"]
        binding = "production" if backend.purpose == "read" else "replica"
        assert fresh.resolve(f"{binding}-{APP}-{KEY}") == args[3]
        if binding == "replica":
            assert not (fresh.root / "bindings" / f"production-{APP}-{KEY}").exists()
        assert not backend.uploads
        with pytest.raises(Hold, match="read-only"):
            backend.open().append(fresh, APP, KEY, pin)


@pytest.mark.parametrize(
    "fault",
    [
        "short",
        "mismatch",
        "null",
        "expiring",
        "retention",
        "marker",
        "reply",
        "encryption",
        "replication",
    ],
)
def test_reject_bad_locked_ack(tmp_path, fault):
    with pytest.raises(Hold):
        cloud.save(Service(fault=fault).open(), *bundle(tmp_path))


@pytest.mark.parametrize(
    "fault",
    [
        "bytes",
        "race",
        "short",
        "mismatch",
        "null",
        "expiring",
        "retention",
        "marker",
        "encryption",
        "replication",
    ],
)
def test_reject_bad_backup(tmp_path, fault):
    args = bundle(tmp_path)
    remote = Service()
    pin = cloud.save(remote.open(), *args)
    backup = Service("restore", fault)
    backup.items = deepcopy(remote.items)
    with pytest.raises(Hold):
        cloud.restore(backup.open(), EvidenceStore(tmp_path / "out"), args[1], KEY, pin)


@pytest.mark.parametrize(
    "fault", ["public", "lock", "off", "acl", "role", "mirror", "deletes"]
)
def test_reject_policy_drift(fault):
    with pytest.raises(Hold):
        Service(fault=fault).open()


@pytest.mark.parametrize("field", ["region", "account", "bucket"])
def test_require_separation(field):
    cfg = deepcopy(CONFIG)
    cfg["primary"][field] = cfg["backup"][field]
    with pytest.raises(Hold):
        stack.render(cfg, "primary")


def test_no_overbroad_fleet_role():
    for side in ("primary", "backup"):
        result = stack.render(CONFIG, side)
        resources = result["Resources"]
        assert all(r["Condition"] == "CorrectTarget" for r in resources.values())
        for k in ("Archive", "Boundary"):
            assert (
                resources[k]["DeletionPolicy"]
                == resources[k]["UpdateReplacePolicy"]
                == "Retain"
            )
        assert (
            resources["Archive"]["Properties"]["ObjectLockConfiguration"]["Rule"][
                "DefaultRetention"
            ]["Mode"]
            == "COMPLIANCE"
        )
        roles = (
            {"Ingest", "Read", "Replication"}
            if side == "primary"
            else {"Restore", "Rescue"}
        )
        assert set(resources) == roles | {"Archive", "Boundary"}
        for name in roles:
            props = resources[name]["Properties"]
            grants = props["Policies"][0]["PolicyDocument"]["Statement"]
            assert all(
                "*" not in a
                and "Delete" not in a
                and "Bypass" not in a
                and "PutObjectRetention" not in a
                for statement in grants
                for a in statement["Action"]
            )
            assert any("s3:PutObject" in s["Action"] for s in grants) == (
                name == "Ingest"
            )
            if name == "Rescue":
                assert (
                    props["AssumeRolePolicyDocument"]["Statement"][0]["Action"]
                    == "sts:AssumeRole"
                )
                assert "Federated" not in str(props)
                assert "RecoveryOperator" in str(props)
            elif name != "Replication":
                criteria = props["AssumeRolePolicyDocument"]["Statement"][0][
                    "Condition"
                ]["StringEquals"]
                assert (
                    criteria["token.actions.githubusercontent.com:sub"]
                    == stack.SUBJECT + stack.ROLES[name.lower()]
                )
                assert (
                    criteria["token.actions.githubusercontent.com:aud"]
                    == "sts.amazonaws.com"
                )
                assert all(CONFIG[side]["bucket"] in s["Resource"] for s in grants)
            else:
                assert props["AssumeRolePolicyDocument"]["Statement"][0][
                    "Principal"
                ] == {"Service": "s3.amazonaws.com"}


def test_no_untracked_bytes_or_mismatched_policy(tmp_path):
    args = bundle(tmp_path)
    args[-1].append(args[0].receipt({"extra": True}))
    service = Service()
    with pytest.raises(Hold):
        cloud.save(service.open(), *args)
    assert not service.items
    with pytest.raises(Hold):
        cloud.Vault(CONFIG, "0" * 64, "restore", "fleet-1-1", call=service.invoke)


def test_aws_cli_sees_only_the_cloud_session(monkeypatch):
    for k in (
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "GH_TOKEN",
        "AWS_ENDPOINT_URL",
        "FLEET_DOCKERHUB_TOKEN",
    ):
        monkeypatch.setenv(k, k)

    def run(cmd, env, **kwargs):
        assert (
            "GH_TOKEN" not in env
            and "FLEET_DOCKERHUB_TOKEN" not in env
            and "AWS_ENDPOINT_URL" not in env
        )
        assert (
            "AWS_SESSION_TOKEN" not in str(cmd)
            and env["AWS_IGNORE_CONFIGURED_ENDPOINT_URLS"] == "true"
        )
        return SimpleNamespace(returncode=1, stderr=b"error (PreconditionFailed)")

    monkeypatch.setattr(cloud.subprocess, "run", run)
    assert cloud.command("us-east-1", "s3api", "put-object", creating=True) is None
    with pytest.raises(Hold):
        cloud.command("us-east-1", "s3api", "get-object")


def test_independent_offline_rescue_cannot_enable_publishing(tmp_path):
    args = bundle(tmp_path)
    remote = Service()
    pin = cloud.save(remote.open(), *args)
    backup = Service("rescue", "expiring")
    backup.items = deepcopy(remote.items)
    fresh = EvidenceStore(tmp_path / "recovered")
    receipt, _, _ = cloud.restore(backup.open(), fresh, args[1], KEY, pin)
    assert (
        receipt["origin"] == "rescue"
        and fresh.resolve(f"rescue-{APP}-{KEY}") == args[3]
    )
    assert not (fresh.root / "bindings" / f"production-{APP}-{KEY}").exists()
    with pytest.raises(Hold):
        backup.open().append(fresh, APP, KEY, pin)
