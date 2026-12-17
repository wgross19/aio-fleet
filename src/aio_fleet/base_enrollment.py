"""Owner-reviewed, private GHCR recovery of the original overlay only.

The workflow token cannot inventory all owner packages or Actions writers.
Review these separately before dispatch. Never infer absence from a 404.
"""

import argparse
import base64
import json
import os
import re
import subprocess
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlencode

from aio_fleet import base_recovery as recovery
from aio_fleet import base_transfer as base
from aio_fleet import registry_readiness as public
from aio_fleet import registry_transport as registry
from aio_fleet import release_gate as gate
from aio_fleet.promotion import Hold
from aio_fleet.qualified_transfer import digest
from aio_fleet.sealed_transfer import _unique

PIN = recovery.BASE_INDEX
TAG = recovery.TAG
NAME = "wgross19/aio-base"
DETAIL = "/users/wgross19/packages/container/aio-base"
REVIEW = {
    "inspect": "none",
    "version": "absent-exclusive",
    "latest": "private-version-fleet-only",
}


def require(condition, reason):
    if not condition:
        raise Hold(reason)


@contextmanager
def exchange(label, *args):
    """Log fixed operation names and numeric status only, never request data."""
    print(f"Base recovery: {label}", flush=True)
    with registry._response(*args) as response:
        status = response.status
        require(type(status) is int and 100 <= status <= 599, "Invalid HTTP status")
        print(f"Base recovery: {label} HTTP {status}", flush=True)
        yield response


def authorize(env, token):
    op = env.get("OPERATION", "inspect")
    stage = env.get("STAGE", "preflight")
    expected = env.get("EXPECTED_INDEX", "")
    review = env.get("OWNER_REVIEW", "none")
    require(
        token
        and stage in ("preflight", "apply")
        and not (stage == "apply" and op == "inspect")
        and op in REVIEW
        and review == REVIEW[op]
        and expected == ("" if op == "inspect" else PIN)
        and base.PREVIOUS == PIN
        and base.BASELINE == TAG
        and base.PUBLIC == ("docker.io/dub19/aio-base", "ghcr.io/" + NAME),
        "Unexpected enrollment operation, review or pins",
    )
    title = f"Base {op} / {review} / {expected or 'inspect'}"
    prefix = "https://api.github.com/repos/" + gate.REPOSITORY + "/"

    def read(url):
        require(url.startswith(prefix), "Unexpected enrollment evidence endpoint")
        record = public.github(url.removeprefix("https://api.github.com"), token)
        if url == prefix + "actions/runs/" + env["GITHUB_RUN_ID"]:
            require(record.get("display_title") == title, "Changed owner review")
        return record

    gate.check_root()
    _, run = gate.check_context(gate.BASE_ENROLLMENT, env, read)
    gate.main_rules(read)
    if op != "inspect":
        gate.environment(
            "registry-publish", gate.REGISTRY, run if stage == "apply" else None, read
        )
    return op, stage


def source():
    for tag in (TAG, "latest"):
        require(
            public.pull("aio-base", tag, registry.HOSTS[0]) == PIN,
            "Docker Hub predecessor changed",
        )


def package(token):
    with exchange(
        "package metadata",
        public.API,
        "GET",
        DETAIL,
        {
            "Authorization": "Bearer " + token,
            "User-Agent": "aio-fleet",
            "Accept": "application/vnd.github+json",
        },
    ) as response:
        data = json.loads(registry._bytes(response), object_pairs_hook=_unique)
        if response.status == 404:
            # Neither GitHub's generic 404 nor the user Packages endpoint's
            # specific response proves that the owner's package is absent.
            require(
                isinstance(data, dict)
                and data.keys() <= {"message", "status", "documentation_url"}
                and (
                    data.get("message") == "Not Found"
                    and data.get("status", "404") == "404"
                    or data.get("message") == "Package not found."
                    and data.get("status") == "404"
                ),
                "Unrecognized package lookup response",
            )
            return None  # Invisible to this workflow. Never an absence proof.
        require(
            response.status == 200
            and data["name"] == "aio-base"
            and data["package_type"] == "container"
            and data["visibility"] == "private"
            and data["owner"]["login"] == "wgross19"
            and data["owner"]["id"] == gate.OWNER
            and data["repository"]["id"] == gate.FLEET_ID
            and data["repository"]["full_name"] == gate.REPOSITORY,
            "Require a private, owner-controlled package linked to Fleet",
        )
        return gate.positive(data["id"])


class Overlay(registry.Endpoint):
    """Reuse digest checks and safe upload sessions at one fixed endpoint.

    This is deliberately separate from ordinary application Grants and
    destinations. The workflow can never request a Docker Hub write grant.
    """

    host = "ghcr.io"
    prefix = "/v2/" + NAME + "/"
    origin = "https://" + host

    def __init__(self, token, op, check, blobs):
        self.op = op
        self.check = check
        self.blobs = blobs
        self.children = {
            d["digest"]: d["mediaType"] for d in json.loads(blobs[PIN[7:]])["manifests"]
        }
        scope = "pull" if op == "inspect" else "pull,push"
        query = urlencode({"service": self.host, "scope": f"repository:{NAME}:{scope}"})
        auth = base64.b64encode(("wgross19:" + token).encode()).decode()
        with exchange(
            "registry grant",
            self.host,
            "GET",
            "/token?" + query,
            {"Authorization": "Basic " + auth},
        ) as response:
            require(response.status == 200, "GHCR grant unavailable")
            value = json.loads(registry._bytes(response, 65536))["token"]
            require(
                isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_./+=:-]+", value),
                "Invalid GHCR grant",
            )
        self._grant = value

    def request(self, method, suffix, body=None, **headers):
        if method not in ("GET", "HEAD"):
            approved = False
            if method == "POST" and suffix == "blobs/uploads/" and body == b"":
                approved = self.op == "version"
            elif method == "PUT" and registry.upload_session_path(
                self.origin, suffix.partition("?")[0]
            ):
                key = Path(body.name).name
                approved = (
                    self.op == "version"
                    and key in self.blobs
                    and "sha256:" + key not in self.children
                    and key != PIN[7:]
                    and suffix.endswith("digest=sha256:" + key)
                    and body.read() == self.blobs[key]
                )
                body.seek(0)
            elif method == "PUT" and isinstance(body, bytes):
                pin = digest(body)
                if pin == PIN:
                    approved = self.op in (
                        "latest",
                        "version",
                    ) and suffix == "manifests/" + (
                        TAG if self.op == "version" else "latest"
                    )
                else:
                    approved = (
                        self.op == "version"
                        and pin in self.children
                        and suffix == "manifests/" + pin
                    )
            require(approved, "Unapproved overlay write")
            print("Base recovery: recheck authority before write", flush=True)
            self.check()
            if suffix in ("manifests/" + TAG, "manifests/latest"):
                source()
                prior = set() if self.op == "version" else {TAG}
                require(
                    self.tags(unlisted=False) == prior
                    and self.read(suffix.split("/")[1]) is None
                    and (not prior or self.read(TAG) == self.blobs[PIN[7:]]),
                    "Registry changed immediately before tagging",
                )
        headers["Authorization"] = "Bearer " + self._grant
        label = {
            ("GET", "tags"): "tag inventory",
            ("GET", "manifests"): "manifest read",
            ("GET", "blobs"): "blob read",
            ("HEAD", "blobs"): "blob lookup",
            ("POST", "blobs"): "start upload",
            ("PUT", "blobs"): "complete upload",
            ("PUT", "manifests"): "write manifest",
        }.get((method, suffix.partition("/")[0]), "registry exchange")
        return exchange(label, self.host, method, self.prefix + suffix, headers, body)

    def tags(self, *, unlisted):
        with self.request("GET", "tags/list") as response:
            # A visible empty repository can be a partially staged package.
            # Only accept it after checking private Fleet-linked metadata.
            require(
                response.status == (404 if unlisted else 200)
                and not response.getheader("Link"),
                "Cannot inspect GHCR tags",
            )
            doc = json.loads(
                registry._bytes(response, 65536), object_pairs_hook=_unique
            )
            if unlisted:
                require(
                    isinstance(doc, dict)
                    and doc.keys() == {"errors"}
                    and isinstance(doc["errors"], list)
                    and len(doc["errors"]) == 1
                    and isinstance(doc["errors"][0], dict)
                    and doc["errors"][0].keys() <= {"code", "message", "detail"}
                    and doc["errors"][0].get("code") == "NAME_UNKNOWN",
                    "Cannot distinguish hidden package from missing target",
                )
                return set()
            require(
                doc["name"] == NAME
                and isinstance(doc["tags"], list)
                and len(doc["tags"]) == len(set(doc["tags"]))
                and set(doc["tags"]) <= {TAG, "latest"},
                "Unexpected or incomplete package tags",
            )
            return set(doc["tags"])


def verify(target, blobs, tags):
    """Read the exact index by digest, its four children, and every blob."""
    index = blobs[PIN[7:]]
    manifests = {d["digest"] for d in json.loads(index)["manifests"]}
    for key, raw in blobs.items():
        pin = "sha256:" + key
        if pin in manifests or pin == PIN:
            require(target.read(pin) == raw, "Registry manifest differs")
        else:
            target.verify_object(pin, len(raw))
    for tag in tags:
        require(target.read(tag) == index, "Registry tag changed")


def enroll(archive, env, token):
    print("Base recovery: verify workflow and review", flush=True)
    op, stage = authorize(env, token)
    print("Base recovery: verify archive", flush=True)
    blobs = recovery.unpack(archive)
    with recovery.checked(blobs) as (_, report, layout, raw):
        require(
            report["original_result"] == "failed"
            and report["index"] == PIN
            and report["archive"] == [recovery.ARCHIVE, recovery.ARCHIVE_SIZE]
            and report["objects"] == 14
            and digest(raw) == PIN,
            "Historical archive changed",
        )
        print("Base recovery: verify Docker Hub predecessors", flush=True)
        source()
        identifier = package(token)
        if stage == "preflight" and identifier is None:
            require(op != "latest", "No private predecessor")
            if op == "version":
                # Reject ambiguous inventory before asking for a deployment.
                # The protected job must independently repeat the full check.
                reader = Overlay(token, "inspect", None, blobs)
                reader.tags(unlisted=True)
                require(
                    reader.read(TAG) is None and reader.read("latest") is None,
                    "Unexpected base manifest",
                )
            require(authorize(env, token) == (op, stage), "Approval changed")
            return "Unlisted to Fleet. Hold for complete owner inventory."
        require(
            (identifier is None) == (op == "version"),
            "Package presence changed. Review the owner inventory again",
        )

        def check():
            require(authorize(env, token) == (op, stage), "Owner approval changed")

        manifest_staged = False

        def check_write():
            nonlocal identifier
            check()
            current = package(token)
            if manifest_staged and identifier is None:
                require(current, "Review partial package before retry")
            else:
                require(current == identifier, "GHCR package changed during transfer")
            identifier = current

        target = Overlay(
            token, op if stage == "apply" else "inspect", check_write, blobs
        )
        tags = target.tags(unlisted=identifier is None)
        if stage == "preflight":
            require(
                TAG in tags and (op == "inspect" or tags == {TAG}),
                "Incomplete or changed private package. Review manually",
            )
            verify(target, blobs, tags)
        elif op == "version":
            require(not tags, "Unexpected existing tag")
            children = target.children
            for key in sorted(blobs):
                if "sha256:" + key not in children and key != PIN[7:]:
                    target.put_blob(layout / "blobs/sha256" / key)
            for pin, media in children.items():
                target.put_manifest(pin, blobs[pin[7:]], media)
                manifest_staged = True
            # GHCR can create the package on the first child manifest.
            # Never tag a graph in a public, unlinked or unverified package.
            check_write()
            require(identifier, "Review partial package before retry")
            target.put_manifest(TAG, raw, registry.INDEX)
            tags = {TAG}
        else:
            require(tags == {TAG}, "Expected only the private version")
            verify(target, blobs, tags)
            target.put_manifest("latest", raw, registry.INDEX)
            tags = {TAG, "latest"}
        if stage == "apply":
            verify(target, blobs, tags)
        check()
        source()
        require(
            package(token) == identifier and target.tags(unlisted=False) == tags,
            "Private package or tag set changed",
        )
        return "Verified private GHCR overlay " + PIN + " " + ",".join(sorted(tags))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    try:
        print(enroll(args.archive, os.environ, os.environ.pop("GH_TOKEN")))
    except (
        Hold,
        KeyError,
        AttributeError,
        TypeError,
        ValueError,
        OSError,
        subprocess.SubprocessError,
    ) as exc:
        # Never emit response text, grants, package metadata or signed URLs.
        if type(exc) is Hold:
            reason = {
                "Missing upload session": "missing upload location",
                "Unexpected upload location": "rejected upload location",
                "Upload origin or repository changed": "rejected upload destination",
                "Unexpected upload session path": "rejected upload path",
                "Upload session supplied a digest": "rejected preset digest",
                "Expected independent environment approval": "approval mismatch",
                "Publisher is not running on current main": "stale workflow",
                "GitHub read unavailable": "GitHub read failed",
                "Unapproved overlay write": "write outside approved graph",
                "Review partial package before retry": "partial package",
                "Registry exchange interrupted. Reconcile before retry": "interrupted exchange",
            }.get(str(exc))
            if reason:
                print("Base recovery: " + reason, flush=True)
        raise SystemExit(
            "Enrollment held. Inspect both registries and owner inventory before another attempt."
        ) from None


if __name__ == "__main__":
    main()
