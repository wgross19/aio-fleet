"""Reconstruct a release from a completed, trusted, first-attempt Fleet run.

Use authenticated Actions metadata as the source of artifact digests. Never
run or unpack application code into the controller's checkout. Do not accept
a passed flag, build URL or an artifact name from the application.
"""

import json
import re
import shutil
import tempfile
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from aio_fleet.archive_audit import BUILD, MAX_TAR, checked_zip
from aio_fleet.candidate_rehearsal import RUNNERS
from aio_fleet.evidence_store import EvidenceStore, _canonical
from aio_fleet.promotion import Hold
from aio_fleet.public_release import DIGEST, SHA
from aio_fleet.qualified_transfer import assemble, digest
from aio_fleet.release_build import WORKFLOW, validate_resources
from aio_fleet.release_owner import REPOSITORY
from aio_fleet.sealed_transfer import _unique, retain
from aio_fleet.upstream import github_token

FLEET_ID = 1337527082
OWNER = 12946247
API = f"https://api.github.com/repos/{REPOSITORY}/actions/"
BUILD_STEPS = (
    "Build one native archive with statements",
    "Retain exact native archive",
)
QUALIFY_STEPS = (
    "Verify archive, platform, source, SBOM, provenance and runtime config",
    "Exercise the downloaded image without rebuilding",
    "Restore the same verified native image before recording qualification",
    "Verify workload limits and redacted diagnostics",
    "Retain completed native observation",
)
NATIVE = {"native.json": 128 * 1024}


def positive(x):
    if type(x) is not int or not 0 < x < 2**63:
        raise Hold("Invalid Actions identity")
    return x


class _Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        dst = urlsplit(newurl)
        if (
            dst.scheme != "https"
            or dst.port not in (None, 443)
            or dst.username is not None
            or not (dst.hostname or "").endswith(
                (
                    ".blob.core.windows.net",
                    ".actions.githubusercontent.com",
                    ".githubusercontent.com",
                )
            )
        ):
            raise Hold("Unexpected Actions artifact redirect")
        return urllib.request.Request(newurl, headers={"User-Agent": "aio-fleet"})


@contextmanager
def response(path):
    if (
        not re.fullmatch("[A-Za-z0-9./_?=-]+", path)
        or ".." in path
        or path.startswith("/")
    ):
        raise Hold("Unexpected Actions path")
    req = urllib.request.Request(
        API + path,
        headers={"User-Agent": "aio-fleet", "Accept": "application/vnd.github+json"},
    )
    token = github_token()
    if not token:
        raise Hold("Actions read token required")
    req.add_unredirected_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.build_opener(_Redirect).open(req, timeout=120) as stream:
            if stream.status != 200:
                raise Hold("Unexpected Actions response")
            yield stream
    except urllib.error.URLError:
        raise Hold("Unable to retrieve Actions evidence") from None


def read(path):
    with response(path) as stream:
        data = stream.read(4 * 1024**2 + 1)
    if len(data) > 4 * 1024**2:
        raise Hold("Oversized Actions response")
    return json.loads(data, object_pairs_hook=_unique)


def download(store, row):
    ref, size = row["digest"], row["size"]
    path = store.root / "objects" / ref[7:]
    if path.exists():
        return store.verify(ref, size)
    with response(f"artifacts/{positive(row['id'])}/zip") as stream:
        return store.ingest(stream, ref, size)


def run_record(run, path, fleet, get=read):
    positive(run)
    if not SHA.fullmatch(fleet) or not re.fullmatch(
        r"\.github/workflows/[a-z-]+\.yml", path
    ):
        raise Hold("Unknown workflow revision")
    row = get("runs/" + str(run))
    wf = get("workflows/" + path.split("/")[-1])
    if (
        row["id"] != run
        or row["event"] != "workflow_dispatch"
        or row["head_sha"] != fleet
        or row["path"] != path
        or row["workflow_id"] != positive(wf["id"])
        or wf["path"] != path
        or wf["state"] != "active"
        or row["head_branch"] != "main"
        or row["status"] != "completed"
        or row["conclusion"] != "success"
        or row["run_attempt"] != 1
        or any(
            row[k]["id"] != FLEET_ID or row[k]["full_name"] != REPOSITORY
            for k in ("repository", "head_repository")
        )
        or any(
            row[k]["id"] != OWNER or row[k]["login"] != "wgross19"
            for k in ("actor", "triggering_actor")
        )
    ):
        raise Hold("Untrusted or incomplete Fleet run")
    return {
        "id": run,
        "attempt": 1,
        "fleet": fleet,
        "path": path,
        "workflow": wf["id"],
        "completed": row["updated_at"],
    }


def observe(run, path, fleet, jobs, artifacts, get=read):
    """Verify every expected job, native runner, mandatory step and ZIP identity."""
    identity = run_record(run, path, fleet, get)
    report = get(f"runs/{run}/attempts/1/jobs?per_page=100")
    if report["total_count"] != len(jobs) or len(report["jobs"]) != len(jobs):
        raise Hold("Unexpected job count")
    receipts = {}
    for row in report["jobs"]:
        name = row["name"]
        if name not in jobs or name in receipts:
            raise Hold("Unexpected or duplicate job")
        label, required = jobs[name]
        steps = [s["name"] for s in row["steps"]]
        if (
            row["run_id"] != run
            or row["run_attempt"] != 1
            or row["head_sha"] != fleet
            or row["labels"] != [label]
            or row["runner_group_name"] != "GitHub Actions"
            or row["status"] != "completed"
            or row["conclusion"] != "success"
            or not steps
            or any(
                s["status"] != "completed" or s["conclusion"] != "success"
                for s in row["steps"]
            )
            or tuple(s for s in steps if s in required) != required
        ):
            raise Hold("Hosted job or required step not verified")
        receipts[name] = positive(row["id"])
    report = get(f"runs/{run}/artifacts?per_page=100")
    if report["total_count"] != len(artifacts) or len(report["artifacts"]) != len(
        artifacts
    ):
        raise Hold("Unexpected artifact count")
    pins = {}
    for art in report["artifacts"]:
        name = art["name"]
        src = art["workflow_run"]
        if (
            name not in artifacts
            or name in pins
            or art["expired"] is not False
            or src["id"] != run
            or src["head_branch"] != "main"
            or src["head_sha"] != fleet
            or src["repository_id"] != FLEET_ID
            or src["head_repository_id"] != FLEET_ID
            or not DIGEST.fullmatch(art["digest"])
            or positive(art["size_in_bytes"]) > artifacts[name]
        ):
            raise Hold("Artifact does not belong to the approved run")
        pins[name] = {
            "id": positive(art["id"]),
            "digest": art["digest"],
            "size": art["size_in_bytes"],
        }
    if (
        len(set(receipts.values())) != len(jobs)
        or len({x["id"] for x in pins.values()}) != len(pins)
        or identity != run_record(run, path, fleet, get)
    ):
        raise Hold("Ambiguous or changed Actions evidence")
    return {**identity, "jobs": receipts, "artifacts": pins}


def requirements(run, apps):
    jobs = {"plan": ("ubuntu-24.04", ())}
    artifacts = {}
    for app, platforms in apps.items():
        for platform in platforms:
            arch = platform.removeprefix("linux/")
            jobs[f"Build {app} {arch}"] = (RUNNERS[arch], BUILD_STEPS)
            jobs[f"Qualify {app} {arch}"] = (RUNNERS[arch], QUALIFY_STEPS)
            artifacts[f"candidate-{run}-1-{app}-{arch}"] = MAX_TAR
            artifacts[f"observation-{run}-1-{app}-{arch}"] = 256 * 1024
    return jobs, artifacts


def platform_names(repo):
    return sorted(repo.get("publish_platforms").split(","))


def collect(store, repo, release, run, observed, fetch=download):
    """No test results are accepted until the native archives have been rehashed."""
    key = release["reservation"]
    app = repo.name
    source = release["source"]
    revision = observed["fleet"]
    if (
        observed["id"] != run
        or observed["attempt"] != 1
        or observed["path"] != WORKFLOW
    ):
        raise Hold("Wrong build run")
    workloads = {}
    raw_pins = {}
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        root = folder / "pairs"
        layout = folder / "layout"
        for platform in platform_names(repo):
            arch = platform.split("/")[1]
            postfix = f"-{run}-1-{app}-{arch}"
            for kind in ("candidate", "observation"):
                name = kind + postfix
                pin = observed["artifacts"][name]
                raw_pins[name] = [pin["digest"], pin["size"]]
                raw = fetch(store, pin)
                files = root / name
                files.mkdir(parents=True)
                with checked_zip(
                    raw, pin["digest"], BUILD if kind == "candidate" else NATIVE
                ) as archive:
                    if kind == "candidate":
                        for filename in BUILD:
                            with (
                                archive.open(filename) as src,
                                (files / filename).open("xb") as dest,
                            ):
                                shutil.copyfileobj(src, dest, 1024**2)
                    else:
                        report = json.loads(
                            archive.read("native.json"), object_pairs_hook=_unique
                        )
                        if (
                            set(report)
                            != {"reservation", "version", "facts", "workload"}
                            or report["reservation"] != key
                            or report["version"] != release["version"]
                        ):
                            raise Hold("Wrong reserved native report")
                        validate_resources(
                            app, report["facts"]["config"], report["workload"]
                        )
                        workloads[platform] = report["workload"]
                        (files / "candidate.json").write_bytes(
                            _canonical(report["facts"])
                        )
        raw, reports = assemble(
            root, layout, app, str(run), "1", revision, source_sha=source
        )
        blobs = layout / "blobs" / "sha256"
        for row in reports.values():
            labels = json.loads(
                (blobs / row["config"][7:]).read_bytes(), object_pairs_hook=_unique
            )["config"]["Labels"]
            if (
                labels["org.opencontainers.image.revision"] != source
                or labels["org.opencontainers.image.version"] != release["version"]
            ):
                raise Hold("Incorrect release labels")
        index = digest(raw)
        size = retain(store, layout, index)
        objects = [
            ["sha256:" + p.name, p.stat().st_size] for p in sorted(blobs.iterdir())
        ]
    if sorted(reports) != platform_names(repo):
        raise Hold("Incomplete release platforms")
    return {
        "repo": repo.github_repo,
        "reservation": key,
        "build_run": str(run),
        "identity": observed,
        "source": source,
        "version": release["version"],
        "index": index,
        "size": size,
        "platforms": {k: v["subject"] for k, v in reports.items()},
        "facts": reports,
        "measurements": workloads,
        "artifacts": raw_pins,
    }, objects


def replay_native(store, repo, build):
    """Reassemble pinned native ZIPs in an isolated scratch store, never refetch."""
    run = positive(build["identity"]["id"])
    release = {name: build[name] for name in ("reservation", "source", "version")}
    observed = build["identity"]
    jobs, names = requirements(run, {repo.name: platform_names(repo)})
    if (
        set(observed["jobs"]) != set(jobs)
        or set(observed["artifacts"]) != set(names)
        or set(build["artifacts"]) != set(names)
        or build["repo"] != repo.github_repo
        or not SHA.fullmatch(observed["fleet"])
        or build["build_run"] != str(run)
    ):
        raise Hold("Wrong retained qualification identity")
    for name, maximum in names.items():
        pin = observed["artifacts"][name]
        if (
            not DIGEST.fullmatch(pin["digest"])
            or not 0 < positive(pin["size"]) <= maximum
            or build["artifacts"][name] != [pin["digest"], pin["size"]]
        ):
            raise Hold("Different retained artifact")

    def local_only(_, pin):
        return store.verify(pin["digest"], pin["size"])

    with tempfile.TemporaryDirectory() as tmp:
        scratch = EvidenceStore(Path(tmp) / "isolated")
        return collect(scratch, repo, release, run, observed, fetch=local_only)
