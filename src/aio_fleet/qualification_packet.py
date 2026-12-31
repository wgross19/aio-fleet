"""Read-only operator export of exact native archives and unsigned test forms."""

import argparse
import json
import os
import stat
import tempfile
from pathlib import Path

from aio_fleet.evidence_store import EvidenceStore, _canonical
from aio_fleet.field_evidence import challenge, inspect_run
from aio_fleet.hosted_receipts import (
    collect,
    observe,
    platform_names,
    positive,
    requirements,
)
from aio_fleet.manifest import load_manifest
from aio_fleet.promotion import Hold
from aio_fleet.public_release import SHA
from aio_fleet.publisher_policy import APPS
from aio_fleet.qualified_transfer import digest
from aio_fleet.release_build import TRIAL, TRIAL_APPS, WORKFLOW, stable
from aio_fleet.release_chain import tip
from aio_fleet.release_ledger import Ledger
from aio_fleet.release_owner import REPOSITORY
from aio_fleet.sealed_transfer import _graph, _unique, recover


def trial(store, manifest, run, fleet, selector="trial", *, retained=None):
    """Check only the selected trial. Never infer its scope from downloaded jobs."""
    if selector not in TRIAL_APPS or not SHA.fullmatch(fleet):
        raise Hold("Choose a trial and an exact Fleet revision")
    apps = {k: platform_names(manifest.repo(k)) for k in TRIAL_APPS[selector]}
    jobs, pins = requirements(positive(run), apps)
    if retained is None:
        observed = observe(run, WORKFLOW, fleet, jobs, pins)
    else:
        observed = retained["identity"]
        artifacts = observed["artifacts"]
        if (
            retained["scope"] != "trial"
            or set(retained["apps"]) != set(apps)
            or observed["fleet"] != fleet
            or positive(observed["id"]) != run
            or positive(observed["attempt"]) != 1
            or observed["path"] != WORKFLOW
            or set(observed["jobs"]) != set(jobs)
            or len({positive(i) for i in observed["jobs"].values()}) != len(jobs)
            or set(artifacts) != set(pins)
            or len({positive(p["id"]) for p in artifacts.values()}) != len(pins)
            or any(positive(artifacts[n]["size"]) > limit for n, limit in pins.items())
        ):
            raise Hold("Trial scope, run or native artifact set changed")

    def local_only(_, pin):
        return store.verify(pin["digest"], pin["size"])

    result = {"scope": "trial", "identity": observed, "apps": {}}
    for name in apps:
        release = {"reservation": "trial", "version": "trial", "source": TRIAL[name]}
        repo = manifest.repo(name)
        if retained is None:
            build, objects = collect(store, repo, release, run, observed)
        else:
            # Reassemble the original ZIPs separately. Check the portable graph
            # below against that result without repairing the saved copy.
            with tempfile.TemporaryDirectory() as tmp:
                scratch = EvidenceStore(Path(tmp) / "replay")
                build, objects = collect(
                    scratch, repo, release, run, observed, fetch=local_only
                )
        with recover(
            store,
            name,
            TRIAL[name],
            str(run),
            build["index"],
            build["size"],
            build["platforms"],
        ) as (_, _, total):
            if total != len(objects):
                raise Hold("Trial graph incomplete")
        result["apps"][name] = {
            "index": build["index"],
            "platforms": build["platforms"],
            "measurements": build["measurements"],
            "objects": total,
            "source": TRIAL[name],
        }
    if retained is None:
        if observe(run, WORKFLOW, fleet, jobs, pins) != observed:
            raise Hold("Hosted trial changed")
    elif _canonical(result) != _canonical(retained):
        raise Hold("Reconstructed trial differs from the retained report")
    return result


def offline(root, manifest, selector, run, fleet, expected):
    """Replay previously observed trial bytes against an independently kept report digest."""
    if selector not in TRIAL_APPS or not all(
        (root / p).is_dir() and not (root / p).is_symlink()
        for p in (".", "evidence", "evidence/objects")
    ):
        raise Hold("Use an existing private trial directory")
    path = root / "trial.json"
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 1024**2:
            raise Hold("Invalid trial report")
        raw = stream.read(1024**2 + 1)
    if len(raw) != info.st_size or digest(raw) != expected:
        raise Hold("Untrusted trial report")
    retained = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(retained, dict):
        raise Hold("Invalid trial report")
    return trial(
        EvidenceStore(root / "evidence", read_only=True),
        manifest,
        run,
        fleet,
        selector,
        retained=retained,
    )


def materialize(store, repo, build, output, *, guard=None):
    """Give the operator a portable, verified OCI layout outside the evidence store."""
    if output.exists() or output.is_symlink() or repo.github_repo != build["repo"]:
        raise Hold("Require a new operator layout for this application")
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        layout = Path(directory) / "candidate"
        _, count = _graph(
            store,
            layout,
            repo.name,
            build["source"],
            build["build_run"],
            build["index"],
            build["size"],
            build["platforms"],
        )
        if guard is not None:
            guard()
        layout.rename(output)
    return count


def packet(store, manifest, app, run, key):
    repo = manifest.repo(app)
    ledger = Ledger(repo)
    state = stable(repo, key, ledger)
    source = ledger.data["active"]["records"]["source"]
    fleet = tip(REPOSITORY)
    build, _ = inspect_run(store, repo, source, key, run, fleet)

    def unchanged():
        if tip(REPOSITORY) != fleet or stable(repo, key, ledger) != state:
            raise Hold("Release changed during packet export")

    unchanged()
    form = challenge(repo, source, build)
    if form.get("docker_man", {}).get("mode"):
        print("Protected Docker Manager evidence mode", form["docker_man"]["mode"])
    output = store.root.parent / "candidate"
    count = materialize(store, repo, build, output, guard=unchanged)
    if form["docker_man"].get("mode") == "dind_verified":
        for name, record in (("identity", build), ("source", source)):
            with (store.root.parent / (name + ".json")).open("xb") as stream:
                stream.write(_canonical(record))
    print("Verified OCI candidate", build["index"], count, "objects")
    for platform, subject in sorted(build["platforms"].items()):
        print(
            platform, "manifest", subject, "config", build["facts"][platform]["config"]
        )
    return form


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", choices=[*TRIAL_APPS, *APPS])
    parser.add_argument("run", type=int)
    parser.add_argument(
        "identity", help="Reservation key for releases or Fleet commit for trials"
    )
    parser.add_argument(
        "root",
        type=Path,
        help="Private output directory (existing only for offline replay)",
    )
    parser.add_argument(
        "--offline-digest",
        help="Recheck an existing trial with the independently saved sha256:... report pin",
    )
    args = parser.parse_args(argv)
    manifest = load_manifest(Path("fleet.yml"))
    if args.offline_digest is not None:
        offline(
            args.root, manifest, args.app, args.run, args.identity, args.offline_digest
        )
        print("Verified retained trial", args.app, args.run, args.offline_digest)
        return
    args.root.mkdir(mode=0o700)
    store = EvidenceStore(args.root / "evidence")
    if args.app in TRIAL_APPS:
        doc = trial(store, manifest, args.run, args.identity, args.app)
        path = args.root / "trial.json"
    else:
        doc = packet(store, manifest, args.app, args.run, args.identity)
        path = args.root / "form.json"
    raw = (json.dumps(doc, indent=2) + "\n").encode()
    with path.open("xb") as out:
        out.write(raw)
    if args.app in TRIAL_APPS:
        print("Retain trial report digest independently", digest(raw))


if __name__ == "__main__":
    main()
