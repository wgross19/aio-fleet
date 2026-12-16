"""Read-only operator export of exact native archives and unsigned test forms."""

import argparse
import json
import tempfile
from pathlib import Path

from aio_fleet.evidence_store import EvidenceStore
from aio_fleet.field_evidence import challenge, inspect_run
from aio_fleet.hosted_receipts import collect, observe, platform_names, requirements
from aio_fleet.manifest import load_manifest
from aio_fleet.promotion import Hold
from aio_fleet.publisher_policy import APPS
from aio_fleet.release_build import TRIAL, WORKFLOW, stable
from aio_fleet.release_chain import tip
from aio_fleet.release_ledger import Ledger
from aio_fleet.release_owner import REPOSITORY
from aio_fleet.sealed_transfer import _graph, recover


def trial(store, manifest, run, fleet):
    """A complete trial is still excluded from the production workflow."""
    apps = {k: platform_names(manifest.repo(k)) for k in APPS}
    spec = requirements(run, apps)
    observed = observe(run, WORKFLOW, fleet, *spec)
    result = {"scope": "trial", "identity": observed, "apps": {}}
    for name in apps:
        release = {"reservation": "trial", "version": "trial", "source": TRIAL[name]}
        build, objects = collect(store, manifest.repo(name), release, run, observed)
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
    if observe(run, WORKFLOW, fleet, *spec) != observed:
        raise Hold("Hosted trial changed")
    return result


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
    output = store.root.parent / "candidate"
    count = materialize(store, repo, build, output, guard=unchanged)
    print("Verified OCI candidate", build["index"], count, "objects")
    for platform, digest in sorted(build["platforms"].items()):
        print(
            platform, "manifest", digest, "config", build["facts"][platform]["config"]
        )
    return form


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", choices=["trial", *APPS])
    parser.add_argument("run", type=int)
    parser.add_argument(
        "identity", help="Reservation key for releases or Fleet commit for trials"
    )
    parser.add_argument("root", type=Path, help="New private local output directory")
    args = parser.parse_args()
    manifest = load_manifest(Path("fleet.yml"))
    args.root.mkdir(mode=0o700)
    store = EvidenceStore(args.root / "evidence")
    doc = (
        trial(store, manifest, args.run, args.identity)
        if args.app == "trial"
        else packet(store, manifest, args.app, args.run, args.identity)
    )
    (args.root / ("trial.json" if args.app == "trial" else "form.json")).write_text(
        json.dumps(doc, indent=2) + "\n"
    )
