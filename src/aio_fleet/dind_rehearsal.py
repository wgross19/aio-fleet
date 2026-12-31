"""Branch-only regression against the unmodified, closed .893 GitHub artifacts."""

import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from aio_fleet import dind_lab as lab
from aio_fleet.journal import transaction

BASE = "44e208c85212837956df460391702c0d2f0c9abf"
HEAD = "355d92000c71035228d7d2ef39bbcd74fca973a6"
RUN = 52814223612
REF = "refs/heads/qualify/gbrain-dind-lab"


def main(stage, env):
    phase = env["PHASE"]
    lab.check(
        phase in lab.PHASES
        and env["GITHUB_EVENT_NAME"] == "push"
        and env["GITHUB_WORKFLOW_REF"]
        == f"{lab.REPOSITORY}/.github/workflows/dind-rehearsal.yml@{REF}"
        and env["GITHUB_ACTOR"] == env["GITHUB_TRIGGERING_ACTOR"] == "wgross19"
        and env["GITHUB_ACTOR_ID"] == str(lab.hosted.OWNER)
        and env["GITHUB_REPOSITORY_ID"] == str(lab.hosted.FLEET_ID)
        and env["GITHUB_REF"] == REF
        and env["GITHUB_RUN_ATTEMPT"] == "1"
        and env["RUNNER_ENVIRONMENT"] == "github-hosted"
        and env["BUILD_RUN"] == str(RUN),
        "rehearsal",
    )
    lab.release_gate.check_root()
    root = Path(env["RUNNER_TEMP"]) / "lab"
    if stage == "read":
        root.mkdir(mode=0o700)
        repo = lab.load_manifest(Path("fleet.yml")).repo(lab.APP)
        ledger = lab.Ledger(repo)
        last = ledger.data["last"]
        source = last["records"]["source"]
        evidence = last["records"]["evidence"]
        lab.check(
            ledger.head == HEAD
            and not ledger.data["active"]
            and not ledger.data.get("writer")
            and lab.tip(lab.REPOSITORY) == BASE
            and last["id"] == lab.REFERENCE.reservation
            and evidence["fleet"] == BASE
            and evidence["build"] == RUN
            and transaction(source) == evidence["source"] == lab.REFERENCE.origin[7:],
            "closed fixture",
        )
        with TemporaryDirectory(dir=root) as tmp:
            store = lab.EvidenceStore(Path(tmp) / "store")
            build, _ = lab.inspect_run(store, repo, source, last["id"], RUN, BASE)
            lab.check(
                build["identity"] == evidence["issuer"]
                and build["index"] == last["image"]["index"] == evidence["index"]
                and build["platforms"] == last["image"]["platforms"]
                and ledger._remote() == HEAD
                and build["source"] == lab.policy.SOURCE
                and build["version"] == lab.REFERENCE.version,
                "original bytes",
            )
            row = lab.candidate(build)
            os.link(store.verify(row["digest"], row["size"]), root / "candidate.zip")
            (root / "config").write_bytes(lab.config_bytes(store, build))
            (root / "input").write_bytes(lab._canonical([build, source]))
        print("Verified original archive and closed index", build["index"])
        return
    lab.check(
        stage == "prepare" and not env.get("GH_TOKEN") and not env.get("GITHUB_TOKEN"),
        "prepare",
    )
    build, source = lab.parse((root / "input").read_bytes())
    kit = lab.fixtures(build, source, root)
    # Only the immediate historical predecessor in this calibration. No .881 claim.
    tag = source["floor"]
    lab.check(tag == "v0.60.890.0-aio.1", "historical floor")
    seed = lab.direct_seed(tag, source["history"][tag][lab.policy.CPU], build)
    tools = lab.render(root, phase, build, (root / "config").read_bytes(), seed)
    ident = {
        "kind": "branch-rehearsal-only",
        "phase": phase,
        "run": int(env["GITHUB_RUN_ID"]),
        "attempt": 1,
        "build": lab.dm.pin(build),
        "controller": env["GITHUB_SHA"],
        "kit": kit,
        "tools": tools,
    }
    (root / "identity.json").write_bytes(lab._canonical(ident))


if __name__ == "__main__":
    main(sys.argv[1], os.environ)
