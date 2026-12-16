"""Local-only, version-pinned release evidence. Never a cloud replica.

The host starts the operation. The GitHub runner never gets an endpoint,
a login to the archive or a way to connect to the server. The storage API
accepts one of the two host-local identities, never an AWS credential chain.
"""

import base64
import os
import re
import stat
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from aio_fleet import locked_archive as bundle
from aio_fleet.evidence_store import _canonical
from aio_fleet.promotion import Hold
from aio_fleet.publisher_policy import APPS
from aio_fleet.qualified_transfer import digest

BUCKET = "aio-fleet-releases"
ENDPOINT = "http://127.0.0.1:8333"
PREFIX = "evidence-v1/"
ORIGIN = "unraid-single-host"
MAX_COUNT = 2201  # validated inventory plus the inventory itself
POLICY = {
    "origin": ORIGIN,
    "bucket": BUCKET,
    "prefix": PREFIX,
    "endpoint": ENDPOINT,
    "cipher": "AES256",
    "published": 3,
    "offsite": False,
}
FINGERPRINT = digest(_canonical(POLICY))[7:]


def require(condition, reason):
    if not condition:
        raise Hold(reason)


def check_request(request, role, retire=None):
    """Constrain the exact origin, method, prefix and version, even after SDK retries."""
    parts = urlsplit(request.url)
    base = "/" + BUCKET
    require(
        role in ("worker", "recovery")
        and f"{parts.scheme}://{parts.netloc}" == ENDPOINT
        and not parts.fragment,
        "Unexpected archive origin",
    )
    pairs = parse_qsl(parts.query, keep_blank_values=True, max_num_fields=8)
    query = dict(pairs)
    require(len(pairs) == len(query), "Ambiguous archive query")
    app = "(?:" + "|".join(map(re.escape, APPS)) + ")"
    candidate = re.escape(PREFIX) + app + r"/[0-9a-f]{64}/"
    releases = r"releases/" + app + "/"
    if parts.path == base:
        prefix = query.get("prefix", "")
        require(
            request.method == "GET"
            and query.get("versions") == ""
            and query.get("max-keys")
            in ({"100", "1000"} if re.fullmatch(releases, prefix) else {"1000"})
            and set(query)
            <= {
                "versions",
                "prefix",
                "max-keys",
                "encoding-type",
                "key-marker",
                "version-id-marker",
            }
            and (re.fullmatch(candidate, prefix) or re.fullmatch(releases, prefix))
            and query.get("key-marker", prefix).startswith(prefix),
            "Unexpected archive listing",
        )
        return
    require(parts.path.startswith(base + "/"), "Unexpected archive bucket")
    name = parts.path[len(base) + 1 :]
    temporary = re.fullmatch(candidate + r"(?:inventory|[0-9a-f]{64})", name)
    published = re.fullmatch(releases + r"[0-9a-f]{64}\.tar", name)
    require(temporary or published, "Unexpected archive object")
    if request.method == "PUT":
        require(
            role == "worker"
            and temporary
            and not query
            and retire is None
            and request.headers.get("If-None-Match") in (b"*", "*")
            and request.headers.get("x-amz-server-side-encryption")
            in (b"AES256", "AES256"),
            "Only encrypted conditional evidence uploads are allowed",
        )
        return
    require(set(query) == {"versionId"}, "An exact version is required")
    v = version(query["versionId"])
    if request.method == "DELETE":
        require(
            role == "worker" and temporary and retire and retire.get(name) == v,
            "Not an approved staging retirement",
        )
        return
    require(request.method in ("GET", "HEAD"), "Unexpected archive method")


def local_client(path, role, *, retire=None):
    """Only credentials for this role mounted into the private worker."""
    import botocore.session
    from botocore.config import Config

    path = Path(path)
    require(role in ("worker", "recovery") and path.name == role, "Wrong archive role")
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as f:
        info = os.fstat(f.fileno())
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1
            and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) in (0o400, 0o600)
            and info.st_size < 512,
            "Private archive credential file required",
        )
        pair = f.read(512).decode("ascii").splitlines()
    require(
        len(pair) == 2
        and re.fullmatch(r"[a-zA-Z0-9]{12,64}", pair[0])
        and re.fullmatch(r"[a-zA-Z0-9+/=_-]{32,128}", pair[1]),
        "Invalid archive credential format",
    )
    require(
        not any(k.startswith(("AWS_", "BOTO_")) for k in os.environ),
        "Use an isolated process without other SDK settings",
    )
    os.environ.update(
        AWS_CONFIG_FILE=os.devnull,
        AWS_SHARED_CREDENTIALS_FILE=os.devnull,
        AWS_EC2_METADATA_DISABLED="true",
        BOTO_CONFIG=os.devnull,
    )
    service = botocore.session.get_session().create_client(
        "s3",
        region_name="us-east-1",
        endpoint_url=ENDPOINT,
        aws_access_key_id=pair[0],
        aws_secret_access_key=pair[1],
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            proxies={},
            retries={"max_attempts": 0},
            read_timeout=240,
            connect_timeout=10,
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )

    approved = dict(retire) if retire is not None else None

    def local(request, **kwargs):
        check_request(request, role, approved)

    service.meta.events.register("before-send.s3", local)
    return service


def _prefix(app, key):
    bundle._route(app, key)
    return PREFIX + app + "/" + key + "/"


def version(value):
    require(
        isinstance(value, str)
        and value != "null"
        and re.fullmatch(r"[-a-zA-Z0-9._/+=:]{1,256}", value),
        "Missing or invalid object version",
    )
    return value


def _checksum(pin):
    return base64.b64encode(bytes.fromhex(pin[0][7:])).decode("ascii")


def _meta(pin):
    return {"sha256": pin[0][7:], "format": "fleet-evidence-v1"}


def _check(result, pin, v):
    require(
        result.get("VersionId") == version(v)
        and result.get("ContentLength") == pin[1]
        and result.get("ChecksumSHA256") == _checksum(pin)
        and result.get("Metadata") == _meta(pin)
        and result.get("ServerSideEncryption") == "AES256"
        and not result.get("DeleteMarker"),
        "Evidence version, metadata, size or checksum changed",
    )


def versions(client, prefix):
    """Never infer absence from a partial page, tombstone or older version."""
    found = {}
    params = {}
    while True:
        page = client.list_object_versions(
            Bucket=BUCKET, Prefix=prefix, MaxKeys=1000, **params
        )
        require(
            type(page.get("IsTruncated")) is bool
            and not page.get("DeleteMarkers")
            and not page.get("CommonPrefixes"),
            "Incomplete or deleted archive entry",
        )
        rows = page.get("Versions", [])
        for row in rows:
            name = row["Key"]
            require(
                name.startswith(prefix)
                and name > params.get("KeyMarker", "")
                and re.fullmatch(r"inventory|[0-9a-f]{64}", name[len(prefix) :])
                and row.get("IsLatest") is True
                and name not in found
                and len(found) < MAX_COUNT,
                "Unexpected object or version history",
            )
            found[name] = version(row.get("VersionId"))
        if not page["IsTruncated"]:
            return found
        require(
            rows and page.get("NextKeyMarker") == rows[-1]["Key"],
            "Unverifiable continuation",
        )
        params = {"KeyMarker": page["NextKeyMarker"]}
        if page.get("NextVersionIdMarker"):
            params["VersionIdMarker"] = version(page["NextVersionIdMarker"])


def _write(client, store, name, pin, known):
    """Resume only on the same exact immutable content, with readback."""
    if name in known:
        v = known[name]
    else:
        with store.open(*pin) as stream:
            answer = client.put_object(
                Bucket=BUCKET,
                Key=name,
                Body=stream,
                ContentLength=pin[1],
                IfNoneMatch="*",
                ServerSideEncryption="AES256",
                Metadata=_meta(pin),
                ChecksumSHA256=_checksum(pin),
                ContentType="application/octet-stream",
            )
        v = version(answer.get("VersionId"))
        require(
            answer.get("ChecksumSHA256") == _checksum(pin), "Upload checksum mismatch"
        )
    _check(
        client.head_object(
            Bucket=BUCKET, Key=name, VersionId=v, ChecksumMode="ENABLED"
        ),
        pin,
        v,
    )
    return v


def _read(client, store, name, pin, v):
    answer = client.get_object(
        Bucket=BUCKET, Key=name, VersionId=version(v), ChecksumMode="ENABLED"
    )
    with closing(answer["Body"]) as stream:
        _check(answer, pin, v)
        store.ingest(stream, *pin)


def _receipt(repo, key, data, root, found):
    return {
        "format": "nas-inventory-v1",
        "origin": ORIGIN,
        "policy": FINGERPRINT,
        "repo": repo.github_repo,
        "reservation": key,
        "inventory": list(root),
        "envelope": data["envelope"],
        "proof": data["proof"],
        "objects": len(found),
        "versions": digest(_canonical(found)),
    }


def prepare(store, repo, key, envelope, proof, pins):
    """Reuse Fleet's exact graph schema under a different policy fingerprint."""
    data = {
        "format": "fleet-archive-v2",
        "repo": repo.github_repo,
        "reservation": key,
        "policy": FINGERPRINT,
        "envelope": list(envelope),
        "proof": list(proof),
        "objects": [
            list(item)
            for item in sorted({bundle._pin(item) for item in [envelope, proof, *pins]})
        ],
    }
    bundle.verify_bundle(store, repo, key, data, FINGERPRINT)
    return bundle._pin(store.receipt(data), bundle.LIMIT)


def _objects(prefix, data):
    return {prefix + pin[0][7:]: tuple(pin) for pin in data["objects"]}


def stage(client, store, repo, key, root):
    """Append precisely this release. No receipt until a complete inventory."""
    prefix = _prefix(repo.name, key)
    root = bundle._pin(root, bundle.LIMIT)
    data = bundle._document(store, root)
    bundle.verify_bundle(store, repo, key, data, FINGERPRINT)
    objects = _objects(prefix, data)
    index = prefix + "inventory"
    objects[index] = root
    known = versions(client, prefix)
    require(
        known.keys() <= objects.keys()
        and (index not in known or known.keys() == objects.keys()),
        "Unexpected or damaged evidence under the reservation",
    )
    # A lost response is reconciled by re-reading the manifest and every
    # expected version. A completed reservation cannot accept another build.
    if index in known:
        _check(
            client.head_object(
                Bucket=BUCKET, Key=index, VersionId=known[index], ChecksumMode="ENABLED"
            ),
            root,
            known[index],
        )
    found = {
        name: _write(client, store, name, pin, known) for name, pin in objects.items()
    }
    require(versions(client, prefix) == found, "Evidence changed during staging")
    return _receipt(repo, key, data, root, found)


def restore(client, store, repo, key, receipt):
    """Require the independently retained receipt and an empty private store."""
    prefix = _prefix(repo.name, key)
    require(
        all(not any((store.root / path).iterdir()) for path in ("objects", "bindings")),
        "Recovery requires a clean evidence store",
    )
    root = bundle._pin(receipt["inventory"], bundle.LIMIT)
    found = versions(client, prefix)
    index = prefix + "inventory"
    require(
        index in found
        and receipt["versions"] == digest(_canonical(found))
        and receipt["policy"] == FINGERPRINT
        and receipt["origin"] == ORIGIN,
        "Version set or storage identity changed",
    )
    _read(client, store, index, root, found[index])
    data = bundle._document(store, root)
    bundle._check_inventory(data, repo, key, FINGERPRINT)
    objects = _objects(prefix, data)
    require(
        found.keys() == set(objects) | {index}
        and _canonical(receipt) == _canonical(_receipt(repo, key, data, root, found)),
        "Recovered objects do not match the pinned inventory",
    )
    for name, pin in objects.items():
        _read(client, store, name, pin, found[name])
    envelope, proof = bundle.verify_bundle(store, repo, key, data, FINGERPRINT)
    require(versions(client, prefix) == found, "Version changed during recovery")
    return envelope, proof
