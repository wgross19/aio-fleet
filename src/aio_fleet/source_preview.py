"""Generate and verify only the paired Dockerfile edits for a frozen daily choice."""

import base64
import difflib
import hashlib
import json
import re
from pathlib import Path

from aio_fleet.journal import SHA, transaction
from aio_fleet.manifest import load_manifest
from aio_fleet.upstream import http_json, version_sort_key

PINS = {
    "fastcrw-aio": ("CRW_VERSION", "CRW_TARBALL_SHA256"),
    "honcho-aio": ("HONCHO_VERSION", "HONCHO_GIT_SHA"),
    "gbrain-aio": ("UPSTREAM_VERSION", "GBRAIN_GIT_SHA"),
}
TAG = re.compile(r"v[0-9]+(?:\.[0-9]+){2,3}")
ARCHIVE = re.compile(r"[a-f0-9]{64}")


def update(repo, entry, original):
    """Never interpret or run the app's Dockerfile. Preserve every other byte."""
    plan = entry["plan"]
    choice = plan["candidate"]
    version, pin = PINS[repo.name]
    expected = [
        item["repo"]
        for item in repo.raw["upstream_monitor"]
        if item.get("version_key") == version
        and item.get("strategy") == "pr"
        and item.get("stable_only") is True
        and item.get("commit_key", item.get("tarball_sha_key")) == pin
        and item.get("dockerfile", "Dockerfile") == "Dockerfile"
    ]
    if (
        entry["id"] != transaction(plan)
        or plan["app"] != repo.name
        or expected != [plan["upstream"]]
        or choice["slot"] != f"{repo.name}/stable/{plan['window_end']}"
        or not SHA.fullmatch(choice["upstream_sha"])
    ):
        raise ValueError("Invalid source reservation")
    tag = choice["tag"]
    digest, pattern = (
        (choice["tarball_sha256"], ARCHIVE)
        if repo.name == "fastcrw-aio"
        else (choice["upstream_sha"], SHA)
    )
    if not TAG.fullmatch(tag) or not pattern.fullmatch(digest):
        raise ValueError("Invalid pin")
    text = original.decode("utf-8")
    if "\r" in text or "\x00" in text:
        raise ValueError("Unexpected Dockerfile encoding")
    before = {}
    for name, value, valid in [(version, tag, TAG), (pin, digest, pattern)]:
        declarations = re.findall(rf"(?im)^[ \t]*ARG[ \t]+{name}\b.*$", text)
        if len(declarations) != 1 or not declarations[0].startswith(f"ARG {name}="):
            raise ValueError("Missing or ambiguous pin")
        old = declarations[0].split("=", 1)[1]
        if not valid.fullmatch(old):
            raise ValueError("Unexpected existing pin")
        before[name] = old
        text = re.sub(rf"(?m)^ARG {name}=.*$", f"ARG {name}={value}", text)
    if before[version] == tag and before[pin] == digest:
        return original
    if (
        version_sort_key(tag) <= version_sort_key(before[version])
        or digest == before[pin]
    ):
        raise ValueError("Downgrade, retag or incomplete pair")
    return text.encode()


def verify(repo, entry, base, current, original, edits):
    if not SHA.fullmatch(base) or current != base:
        raise ValueError("Base moved")
    desired = update(repo, entry, original)
    if desired == original or edits != {"Dockerfile": desired}:
        raise ValueError("Unexpected content, no change or extra path")
    return hashlib.sha256(desired).hexdigest()


def preview(repo, entry):
    root = "https://api.github.com/repos/" + repo.github_repo

    def head():
        sha = http_json(root + "/git/ref/heads/main")["object"]["sha"]
        if not SHA.fullmatch(sha):
            raise ValueError("Malformed head")
        return sha

    base = head()
    file = http_json(root + "/contents/Dockerfile?ref=" + base)
    if (
        file["type"] != "file"
        or file["path"] != "Dockerfile"
        or file["encoding"] != "base64"
    ):
        raise ValueError("Dockerfile missing")
    original = base64.b64decode("".join(file["content"].splitlines()), validate=True)
    if len(original) != file["size"]:
        raise ValueError("Incomplete file")
    changed = update(repo, entry, original)
    current = head()
    if current != base:
        raise ValueError("Base moved")
    report = {
        "app": repo.name,
        "transaction": entry["id"],
        "base": base,
        "original_sha256": hashlib.sha256(original).hexdigest(),
    }
    if changed == original:
        return {**report, "result": "already pinned"}
    checksum = verify(repo, entry, base, current, original, {"Dockerfile": changed})
    patch = difflib.unified_diff(
        original.decode().splitlines(True),
        changed.decode().splitlines(True),
        "a/Dockerfile",
        "b/Dockerfile",
        n=0,
    )
    return {**report, "result": "proposed", "sha256": checksum, "diff": "".join(patch)}


def main():
    state = json.loads(Path("daily.json").read_text())
    manifest = load_manifest(Path("fleet.yml"))
    proposals = []
    for app, entry in state["apps"].items():
        if entry["plan"]["candidate"]:
            proposals.append(preview(manifest.repo(app), entry))
    Path("proposals.json").write_text(json.dumps(proposals, indent=2) + "\n")
    for item in proposals:
        print(item["app"], item["base"], item["result"], item.get("sha256", ""))


if __name__ == "__main__":
    main()
