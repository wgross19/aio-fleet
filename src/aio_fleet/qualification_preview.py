"""Read-only dry run of the sealed candidate selection and both proposed edits.

Review aids only. No reservation, candidate build, release admission or Git writes
to remote repositories. Upstream paths and release notes can add coverage only.
"""

import argparse
import difflib
import hashlib
import json
import re
import subprocess
from pathlib import Path

from aio_fleet import dind_lab as lab
from aio_fleet import release_chain as chain
from aio_fleet import release_controller as controller
from aio_fleet import release_gate, source_preview
from aio_fleet.manifest import load_manifest
from aio_fleet.promotion import Hold
from aio_fleet.publisher_policy import APPS
from aio_fleet.release_build import policy
from aio_fleet.release_ledger import Ledger
from aio_fleet.release_owner import REPOSITORY

RISK = {
    "authentication": r"auth|credential|grant|access|permission|session|token",
    "migration": r"migrat|schema|postgres|\.sql$|database",
    "storage": r"mount|volume|storage|persist|checkout|writer|backup|restore",
    "dependencies": r"lock|package[.]json|dependencies|requirements|security",
    "embedding": r"embed|vector|provider|model",
    "runtime": r"rootfs|docker|config|entrypoint|startup|runtime|health",
    "breaking": r"breaking|deprecat",
}
SIGNALS = {
    "auth": ("authentication",),
    "config": ("runtime",),
    "docker": ("runtime", "storage"),
    "env": ("runtime",),
    "mail": ("runtime", "authentication"),
    "migration": ("migration",),
    "otel": ("runtime",),
    "port": ("runtime",),
    "postgres": ("migration", "storage"),
    "redis": ("storage",),
    "volume": ("storage",),
    "breaking": ("breaking",),
}
SPECIFIC = {
    "gbrain-aio": [
        "writer reservations",
        "authenticated MCP",
        "provider and vector identity",
        "multi-source restore",
    ],
    "fastcrw-aio": [
        "persistent paths",
        "custom TOML",
        "render and search",
        "key separation",
    ],
    "honcho-aio": ["PostgreSQL and Redis", "sessions", "uploads", "background work"],
}


def coverage(app, history, paths):
    return release_checks(history, paths, extra=SPECIFIC[app])


def release_checks(history, paths, *, extra=()):
    """Shared image baseline. An enrolled profile may add checks, never remove them."""
    risks = set()
    for item in history:
        for signal in item["signals"]:
            risks.update(SIGNALS.get(signal, ("unknown",)))
    if not paths:
        risks.add("unknown")
    for path in paths or ():
        matched = False
        for name, pattern in RISK.items():
            if re.search(pattern, path, re.IGNORECASE):
                matched = True
                risks.add(name)
        if (
            not matched
            or "\ufffd" in path
            or "\\" in path
            or not path.isprintable()
            or any(p in ("", ".", "..") for p in path.split("/"))
        ):
            risks.add("unknown")
    if not risks:
        risks.add("runtime")
    return {
        "checks": [
            "full required checks",
            "native identity",
            "fresh install",
            "saved templates",
            "direct upgrades",
            "recreation",
            "independent restore",
            "negative cases",
            "cleanup",
            *extra,
        ],
        "review": sorted(risks),
        "extended": sorted(
            RISK if "unknown" in risks or "breaking" in risks else risks
        ),
    }


def paths_between(gitdir, before, after):
    if (
        not chain.SHA.fullmatch(before)
        or not chain.SHA.fullmatch(after)
        or before == after
    ):
        raise Hold("Expected distinct, exact upstream pins")
    raw = subprocess.check_output(
        [
            "git",
            "--no-replace-objects",
            "--git-dir",
            str(gitdir),
            "diff",
            "--no-textconv",
            "--no-ext-diff",
            "--no-renames",
            "--ignore-submodules=none",
            "--name-only",
            "-z",
            before,
            after,
            "--",
        ],
        timeout=90,
    )
    if not raw or not raw.endswith(b"\0"):
        raise Hold("Unknown upstream changes")
    return raw[:-1].decode("utf-8", "replace").split("\0")


def proposals(repo, entry, original, preview):
    """Reproduce both byte sets and compare every hash with independent preview."""
    draft = source_preview.update(repo, entry, original["Dockerfile"])
    base = preview["base"]
    source_preview.verify(
        repo, entry, base, base, original["Dockerfile"], {"Dockerfile": draft}
    )
    edits = {"Dockerfile": draft, **chain.metadata(repo, entry, original)}
    if (
        set(edits) != set(original)
        or any(edits[k] == original[k] for k in edits)
        or {k: hashlib.sha256(v).hexdigest() for k, v in edits.items()}
        != preview["files"]
    ):
        raise Hold("Generated proposal differs from reviewed files")
    return edits


def local_controller():
    root = Path(__file__).resolve().parents[2]

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(root), *args], text=True
        ).strip()

    return {
        "base": git("rev-parse", "HEAD"),
        "dirty": bool(git("status", "--porcelain")),
        "preview_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    }


def inspect(ledger, doc, version, upstream=None):
    repo = ledger.repo
    if not ledger.data or ledger.data.get("writer") or ledger.data.get("active"):
        raise Hold("A writer or reservation already exists. Inspect it first.")
    release_gate.enrolled(repo.name, doc)
    fleet = chain.tip(REPOSITORY)
    prepared = controller.inspect(ledger, doc, "reserve", "", None, None)
    if not prepared or not prepared[1]:
        raise Hold("No eligible stable release in this window")
    entry, selected, origin = prepared
    if selected != version:
        raise Hold(f"Selection changed to {selected}. Review before continuing.")
    preview = chain.preview(repo, entry)
    if preview["base"] != origin["base"] or preview["version"] != version:
        raise Hold("Application moved")
    _, files = chain.tree(repo.github_repo, origin["base"], chain.http_json)
    original = {
        k: chain.file_at(repo.github_repo, files, k, chain.http_json)
        for k in ("Dockerfile", "README.md", "CHANGELOG.md", repo.name + ".xml")
    }
    edits = proposals(repo, entry, original, preview)
    choice = entry["plan"]["candidate"]
    diff = None
    if upstream:
        prior = ledger.data["last"]["claim"]["upstream_sha"]
        diff = paths_between(upstream, prior, choice["upstream_sha"])
    result = {
        "kind": "preview-only",
        "local_controller": local_controller(),
        "fleet": fleet,
        "ledger": ledger.head,
        "plan": preview,
        "policy": chain.transaction(doc),
        "review_pin": controller.review_pin(prepared),
        "history": choice["history"],
        "upstream": choice["upstream_sha"],
        "previous": origin["versions"],
        "paths_examined": len(diff or []),
        "coverage": coverage(repo.name, choice["history"], diff),
    }
    if repo.name == lab.APP:
        baseline = lab.fetch(
            f"{lab.policy.APP}/{lab.policy.SOURCE}/{lab.XML}",
            lab.dm.profile()[1]["00"]["source"],
        )
        result["profile"] = lab.prospective(version, baseline, edits[lab.XML], origin)
    if (
        chain.tip(REPOSITORY) != fleet
        or ledger._remote() != ledger.head
        or chain.tip(repo.github_repo) != preview["base"]
    ):
        raise Hold("Preview invalidated by concurrent changes")
    return result, original, edits


def write(folder, result, original, edits):
    folder.mkdir(mode=0o700)
    for group in ("source", "release"):
        with (folder / (group + ".patch")).open("xb") as out:
            for path, data in edits.items():
                if (group == "source") == (path == "Dockerfile"):
                    for line in difflib.diff_bytes(
                        difflib.unified_diff,
                        original[path].splitlines(True),
                        data.splitlines(True),
                        ("a/" + path).encode(),
                        ("b/" + path).encode(),
                    ):
                        out.write(line)
                        if not line.endswith(b"\n"):
                            out.write(b"\n\\ No newline at end of file\n")
    with (folder / "preview.json").open("x") as out:
        print(json.dumps(result, indent=2, sort_keys=True), file=out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", choices=APPS)
    parser.add_argument(
        "version", help="Expected AIO version, including v prefix and wrapper revision"
    )
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--upstream",
        type=Path,
        help="Trusted local bare Git repository containing both exact upstream objects",
    )
    args = parser.parse_args()
    repo = load_manifest(Path("fleet.yml")).repo(args.app)
    result, before, after = inspect(Ledger(repo), policy(), args.version, args.upstream)
    write(args.output, result, before, after)
    print("Preview only", result["plan"]["version"], result["review_pin"])


if __name__ == "__main__":
    main()
