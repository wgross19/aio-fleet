"""Disposable worker processes. Never import the user's production settings or targets."""
import base64
import io
import json
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, "/opt/fleet")
import entrypoint
import botocore.session
from botocore.config import Config
from botocore.exceptions import ClientError, EndpointConnectionError
from aio_fleet import nas_archive as n, nas_custody as c
from aio_fleet.evidence_store import EvidenceStore, _canonical
from aio_fleet.promotion import Hold

b = n.BUCKET
fleet, head = "f" * 40, "e" * 40
app = "fastcrw-aio"
repo = entrypoint.worker.load_manifest(Path("fleet.yml")).repo(app)
lab = Path("/lab")


def init():
    actions = ["Read:" + b, "List:" + b]
    identities = []
    for k, perms in {
        "owner": ["Admin", "Read", "Write", "List"],
        "worker": actions + ["Write:" + b],
        "recovery": actions,
    }.items():
        a, s = secrets.token_hex(10), secrets.token_hex(32)
        (lab / k).write_text(a + "\n" + s + "\n")
        identities.append(dict(name=k, actions=perms, credentials=[dict(accessKey=a, secretKey=s)]))
    folder = lab / "server"
    folder.mkdir()
    (folder / "kek").write_text(secrets.token_hex(32))
    (folder / "s3.json").write_text(json.dumps(dict(identities=identities)))


def direct(pair, timeout=5):
    a, s = pair.decode().splitlines()
    return botocore.session.get_session().create_client(
        "s3", region_name="us-east-1", endpoint_url=n.ENDPOINT,
        aws_access_key_id=a, aws_secret_access_key=s,
        config=Config(signature_version="s3v4", s3={"addressing_style":"path"},
            proxies={}, retries={"max_attempts":0}, connect_timeout=2, read_timeout=timeout,
            request_checksum_calculation="when_required",response_checksum_validation="when_required"))


def ready(client):
    for _ in range(120):
        try:
            client.head_bucket(Bucket=b)
            return True
        except EndpointConnectionError:
            pass
        except ClientError as exc:
            code = exc.response["ResponseMetadata"]["HTTPStatusCode"]
            if code == 404:
                return False
            if code < 500:
                raise
        time.sleep(.5)
    raise RuntimeError("startup")


def configure(client):
    assert not ready(client)
    client.create_bucket(Bucket=b)
    client.put_bucket_versioning(Bucket=b, VersioningConfiguration={"Status":"Enabled"})
    assert client.get_bucket_versioning(Bucket=b)["Status"] == "Enabled"
    print("Fresh versioned bucket ready")


def write(client, store):
    key, pin, attestor, _, docs = json.loads(Path("/fixture").read_bytes())
    for doc in docs:
        raw = doc.encode() if isinstance(doc, str) else base64.b64decode(doc[0], validate=True)
        store.ingest(io.BytesIO(raw), n.digest(raw), len(raw))
    c.verify_material(store, repo, key, pin, fleet, 42, attestor)
    original = client.put_object
    calls = 0

    def lose(**kw):
        nonlocal calls
        result = original(**kw)
        calls += 1
        if calls == 3:
            raise TimeoutError("simulated lost acknowledgement")
        return result

    client.put_object = lose
    try:
        n.stage(client, store, repo, key, pin)
    except TimeoutError as exc:
        assert str(exc) == "simulated lost acknowledgement"
    else:
        raise AssertionError("fault not injected")
    client.put_object = original
    prefix = n._prefix(app, key)
    before = n.versions(client, prefix)
    assert len(before) == 3 and prefix+"inventory" not in before
    receipt = n.stage(client, store, repo, key, pin)
    after = n.versions(client, prefix)
    assert before.items() <= after.items()
    assert receipt == n.stage(client, store, repo, key, pin)
    assert len(after) == len(docs) == receipt["objects"]
    print("Verified encrypted versions, lost reply and exact repeat", len(after), file=sys.stderr)
    print(json.dumps([key,receipt,attestor]))


def read(client, store, row, damaged):
    key, receipt, attestor = row
    if damaged:
        try:
            n.restore(client,store,repo,key,receipt)
        except Hold as exc:
            assert str(exc) in {"Unexpected object or version history", "Version set or storage identity changed"}
            print("Conflicting inventory version rejected")
            return
        raise AssertionError("corruption accepted")
    private = store.root / "sign"
    tool = "/usr/bin/ssh-keygen"
    subprocess.run([tool,"-q","-t","ed25519","-N","","-f",str(private)],check=True)
    recovery = " ".join(private.with_suffix(".pub").read_text().split()[:2])
    record = c.recover(client,store,repo,key,receipt,head,fleet,42,attestor,recovery)
    signature = subprocess.run([tool,"-Y","sign","-n",c.NAMESPACE,"-f",str(private),"-"],
        input=_canonical(record),capture_output=True,check=True).stdout.decode()
    signed = {"document":record,"signature":signature}
    assert c.verify_response(signed,record,recovery) == record["recovery"]
    print("Cold restore and independent signature verified", receipt["objects"], record["index"])


def run(mode):
    if not __debug__ or os.geteuid()!=1000 or n.ENDPOINT != "http://127.0.0.1:8333":
        raise RuntimeError("unexpected runtime")
    os.umask(0o077)
    if mode=="init":
        return init()
    pair = sys.stdin.buffer.read(513)
    if mode=="setup":
        return configure(direct(pair))
    if mode=="ready":
        admin = direct(pair)
        for _ in range(20):
            if ready(admin):
                assert admin.get_bucket_versioning(Bucket=b)["Status"] == "Enabled"
                print("Restarted with versioning enabled")
                return
            time.sleep(.5)
        raise RuntimeError("restart")
    row = None if mode=="stage" else json.loads(Path("/receipt").read_bytes())
    if mode=="corrupt":
        # The store can serve reads before it can allocate a new volume after restart.
        # Attempt the intentional write once. Require independent version readback.
        admin = direct(pair, timeout=90)
        name = n._prefix(app, row[0]) + "inventory"
        first = admin.head_object(Bucket=b, Key=name)["VersionId"]
        started = time.monotonic()
        second = admin.put_object(Bucket=b, Key=name, Body=b"corrupted",
                                  ServerSideEncryption="AES256")["VersionId"]
        elapsed = time.monotonic() - started
        assert n.version(first) != n.version(second)
        result = admin.list_object_versions(Bucket=b, Prefix=name, MaxKeys=3)
        assert result["IsTruncated"] is False and not result.get("DeleteMarkers")
        items = result["Versions"]
        assert len(items) == 2 and {(i["Key"], i["VersionId"], i["IsLatest"]) for i in items} == {
            (name, first, False), (name, second, True)}
        assert admin.get_object(Bucket=b, Key=name, VersionId=second)["Body"].read() == b"corrupted"
        print("Two inventory versions confirmed, conflicting write seconds", round(elapsed, 2))
        return
    if mode=="restore":
        try:
            direct(pair).put_object(Bucket=b,Key=n._prefix(app,row[0])+"0"*64,Body=b"forbidden",ServerSideEncryption="AES256")
        except ClientError as exc:
            assert exc.response["ResponseMetadata"]["HTTPStatusCode"] == 403
            print("Read-only identity denied writes")
        else:
            raise AssertionError("reader wrote data")
    role = "worker" if mode=="stage" else "recovery"
    with entrypoint.credential(role,io.BytesIO(pair)):
        client=n.local_client(entrypoint.worker.isolate(role),role)
        store=EvidenceStore(Path("/tmp/store"))
        if mode=="stage":
            write(client,store)
        else:
            read(client,store,row,mode=="reject")


if __name__=="__main__":
    try:
        run(sys.argv[1])
    except Exception as exc:
        code=exc.response["Error"]["Code"] if isinstance(exc,ClientError) else "-"
        raise SystemExit(f"Trial stopped {sys.argv[1]} {type(exc).__name__} {code}") from None
