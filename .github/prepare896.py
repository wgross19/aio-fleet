"""A single disposable, read-only .896 push rehearsal. Never a release receipt."""

import hashlib
import os
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

from aio_fleet import dind_lab as lab
from aio_fleet.archive_audit import BUILD, MAX_TAR, check_graph, checked_zip
from aio_fleet.public_release import DIGEST, SHA

BUILD_SHA = "c1755e0e559f7f888f13e027a69d6d5a029c64ac"
APP_SHA = "aa6db178ba95395a38c7b062378fb0fd80516521"
APP_TREE = "00540db98955fe2208c8ff0ca162e2bd25294e98"
TEMPLATE = "96d091be6ae5d94254ebf65c87ed0e2f4b3fce880d86d04dc8fd332673e723e1"
VERSION = "v0.60.896.0-aio.1"
BRANCH = "rehearsal/gbrain-896-lab"
WORKFLOW = ".github/workflows/shadow-lab.yml"
CPU = lab.policy.CPU
KIND = "branch-only-gbrain-896"
# Public linux/amd64 manifest digests from the last closed channel.
PREVIOUS = {
    "v0.60.893.0-aio.1": "sha256:f6aa081e62f037affd1621de5f33df06360b77c8c609cb766532e299c96d0e50",
    "v0.60.890.0-aio.1": "sha256:5c2baaf7ede3f0cd1621b5a812ec1f043eb8bb066fd96abf3c4c98224c7291d8",
}


def checkout(path, ref="HEAD"):
    return subprocess.check_output(
        ["git", "-C", str(path), "rev-parse", "--verify", ref], text=True
    ).strip()


def pin(ident, size, digest):
    lab.check(DIGEST.fullmatch(digest) and lab.hosted.positive(size) <= MAX_TAR, "ZIP")
    return {"id": lab.hosted.positive(ident), "size": size, "digest": digest}


def unpack(path, archive, run, controller):
    """Verify bytes before reading the OCI graph. Never extract arbitrary paths."""
    lab.check(
        path.is_file()
        and not path.is_symlink()
        and path.stat().st_size == archive["size"],
        "original ZIP",
    )
    with (
        checked_zip(path, archive["digest"], BUILD) as z,
        tempfile.TemporaryFile() as stream,
    ):
        with z.open("image.tar") as source:
            shutil.copyfileobj(source, stream, 1024**2)
        stream.seek(0)
        sha = hashlib.file_digest(stream, "sha256").hexdigest()
        index = z.read("index").decode("ascii").strip()
        lab.check(
            z.read("checksum").decode("ascii").strip() == sha
            and DIGEST.fullmatch(index),
            "native checksum",
        )
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r:") as tar:
            facts, _ = check_graph(
                tar, index, lab.APP, "amd64", str(run), expected=APP_SHA
            )
            config = tar.extractfile("blobs/sha256/" + facts["config"][7:]).read()
    return {
        "kind": KIND,
        "build_run": run,
        "controller": controller,
        "archive": archive,
        "source": APP_SHA,
        "tree": APP_TREE,
        "version": VERSION,
        "config": facts["config"],
        "manifest": facts["subject"],
        "index": index,
        "facts": {
            **facts,
            "attempt": "1",
            "archive_sha256": sha,
            "fleet_revision": controller,
        },
    }, config


def render_input(build, config, run, controller, archive):
    """Map actual OCI facts into the shared script renderer in memory only."""
    facts = build["facts"]
    labels = lab.parse(config)["config"]["Labels"]
    lab.check(
        build["kind"] == KIND
        and build["archive"] == archive
        and build["source"]
        == facts["revision"]
        == labels["org.opencontainers.image.revision"]
        == APP_SHA
        and build["tree"] == APP_TREE
        and build["version"] == labels["org.opencontainers.image.version"] == VERSION
        and build["build_run"] == lab.hosted.positive(run)
        and facts["fleet_run"] == str(run)
        and facts["attempt"] == "1"
        and controller == BUILD_SHA
        and build["controller"] == facts["fleet_revision"] == controller
        and facts["app"] == lab.APP
        and facts["platform"] == CPU
        and build["index"] == facts["index"]
        and build["manifest"] == facts["subject"]
        and build["manifest"] not in PREVIOUS.values()
        and build["config"] == facts["config"] == lab.digest(config)
        and all(
            DIGEST.fullmatch(facts[k])
            for k in ("subject", "index", "provenance", "sbom")
        )
        and lab.hosted.positive(facts["packages"]),
        "shadow metadata",
    )
    key = f"candidate-{run}-1-gbrain-aio-amd64"
    return {
        "kind": KIND,
        "repo": lab.policy.APP,
        "version": VERSION,
        "source": APP_SHA,
        "build_run": str(run),
        "identity": {
            "fleet": controller,
            "attempt": 1,
            "id": run,
            "artifacts": {key: archive},
        },
        "artifacts": {key: [archive["digest"], archive["size"]]},
        "facts": {CPU: facts},
        "platforms": {CPU: facts["subject"]},
        "index": facts["index"],
    }


def fixture_kit(root, app, inputs, public=None):
    lab.check(
        checkout(app) == APP_SHA and checkout(app, "HEAD^{tree}") == APP_TREE,
        "prospective checkout",
    )
    xml = (app / lab.XML).read_bytes()
    lab.check(lab.digest(xml)[7:] == TEMPLATE, "prospective XML")

    def read(path, sha):
        if path == f"{lab.policy.APP}/{APP_SHA}/{lab.XML}":
            data = xml
        elif public is not None:
            # Offline replay may only read the retained public set.
            for file in public.iterdir():
                if (
                    file.is_file()
                    and not file.is_symlink()
                    and file.stat().st_size <= 524288
                ):
                    data = file.read_bytes()
                    if lab.digest(data)[7:] == sha:
                        return data
            raise ValueError("Missing pinned public input " + path)
        else:
            data = lab.fetch(path, sha)
        lab.check(lab.digest(data)[7:] == sha, "public inputs")
        return data

    # Only the reviewed XML checksum is needed by fixtures(). No release PR exists.
    hashes = {"state": {"release_pr": {"files": {lab.XML: TEMPLATE}}}}
    return lab.fixtures(inputs, hashes, root, read)


def observation(root, build, config, inputs, kit, run, head, phase):
    lab.check(
        phase in lab.PHASES
        and SHA.fullmatch(head)
        and lab.hosted.positive(run) > build["build_run"],
        "lab selectors",
    )
    seeds = "".join(
        lab.direct_seed(tag, digest, inputs) for tag, digest in PREVIOUS.items()
    )
    tools = lab.render(root, phase, inputs, config, seeds)
    return {
        "kind": KIND,
        "phase": phase,
        "run": run,
        "attempt": 1,
        "controller": head,
        "build": lab.dm.pin(build),
        "kit": kit,
        "tools": tools,
        "previous": PREVIOUS,
        "worker": lab.digest((Path(".github/shadow-worker.sh")).read_bytes()),
    }


def prepare(env):
    os.umask(0o077)
    ref = "refs/heads/" + BRANCH
    lab.check(
        env["GITHUB_REF"] == ref
        and env["GITHUB_EVENT_NAME"] == "push"
        and env["GITHUB_REPOSITORY"] == lab.REPOSITORY
        and env["GITHUB_WORKFLOW_REF"] == f"{lab.REPOSITORY}/{WORKFLOW}@{ref}"
        and env["GITHUB_ACTOR"] == env["GITHUB_TRIGGERING_ACTOR"] == "wgross19"
        and env["GITHUB_ACTOR_ID"] == str(lab.hosted.OWNER)
        and env["GITHUB_REPOSITORY_ID"] == str(lab.hosted.FLEET_ID)
        and env["GITHUB_RUN_ATTEMPT"] == "1"
        and env["RUNNER_ENVIRONMENT"] == "github-hosted"
        and env["PHASE"] in lab.PHASES
        and env["APP_SHA"] == APP_SHA
        and env["GITHUB_SHA"] == checkout(".")
        and not any(
            env.get(k)
            for k in ("GH_TOKEN", "GITHUB_TOKEN", "DOCKER_HOST", "DOCKER_CONTEXT")
        ),
        "branch-only environment",
    )
    archive = pin(int(env["ZIP_ID"]), int(env["ZIP_SIZE"]), env["ZIP_SHA"])
    run, controller = int(env["BUILD_RUN"]), env["BUILD_SHA"]
    root = Path(env["RUNNER_TEMP"]) / "lab"
    root.mkdir(mode=0o700)
    original = Path(env["IMAGE_ZIP"])
    lab.check(original.is_file() and not original.is_symlink(), "candidate file")
    os.link(original, root / "candidate.zip")
    build, config = unpack(root / "candidate.zip", archive, run, controller)
    inputs = render_input(build, config, run, controller, archive)
    kit = fixture_kit(root, Path(env["APP_DIR"]), inputs)
    ident = observation(
        root,
        build,
        config,
        inputs,
        kit,
        int(env["GITHUB_RUN_ID"]),
        env["GITHUB_SHA"],
        env["PHASE"],
    )
    (root / "identity.json").write_bytes(lab._canonical(ident))
    (root / "config").write_bytes(config)
    metadata = root / "metadata"
    metadata.mkdir(mode=0o700)
    (metadata / "build.json").write_bytes(lab._canonical(build))
    (metadata / "config.json").write_bytes(config)
    print(
        "Verified disposable .896 build", build["manifest"], "config", build["config"]
    )


if __name__ == "__main__":
    prepare(os.environ)
