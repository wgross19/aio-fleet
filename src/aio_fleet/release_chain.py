"""Generate deterministic release files and independently verify both merged PRs.

The only caller-supplied selectors used for reads are positive PR numbers. The
base and daily entry must come from the channel reservation. No app checkout,
archive extraction, or app code runs on the controller.
"""

import argparse
import base64
import hashlib
import json
import re
from datetime import date, datetime, time, timedelta
from pathlib import Path

from defusedxml.ElementTree import fromstring

from aio_fleet import source_evidence as source
from aio_fleet.ca_quality import quality
from aio_fleet.changelog import encode_for_template, generated_note
from aio_fleet.customer_notes import markdown
from aio_fleet.daily_release import EASTERN
from aio_fleet.journal import transaction, validate_entry
from aio_fleet.manifest import AMD64, load_manifest
from aio_fleet.nightly import discover
from aio_fleet.public_release import SHA, decide
from aio_fleet.publisher_policy import APPS, _unique, destinations, reviewed_text
from aio_fleet.saved_template import saved_template_failures
from aio_fleet.source_preview import TAG, update, verify
from aio_fleet.upstream import http_json, resolve_github_tarball_sha
from aio_fleet.validators import _generic_xml_failures

CATALOG = "wgross19/awesome-unraid"
START = "<!-- fleet:upgrade -->"
END = "<!-- /fleet:upgrade -->"


def github(repository):
    if repository not in [
        "wgross19/aio-fleet",
        CATALOG,
        *("wgross19/" + app for app in APPS),
    ]:
        raise ValueError("Unregistered repository")
    return "https://api.github.com/repos/" + repository


def oid(value):
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise ValueError("Invalid Git object")
    return value


def blob_id(data):
    return hashlib.sha1(
        f"blob {len(data)}\0".encode() + data, usedforsecurity=False
    ).hexdigest()


def tip(repository, read=http_json):
    obj = read(github(repository) + "/git/ref/heads/main")["object"]
    if obj["type"] != "commit":
        raise ValueError("Unexpected main target")
    return oid(obj["sha"])


def tree(repository, ref, read):
    """Read a directory. For identity checks pass the tree object ID.

    GitHub can return the requested commit ID when a commit is used to
    list its root directory. Only a tree lookup identifies the tree itself.
    """
    result = read(github(repository) + "/git/trees/" + oid(ref))
    files = {
        row["path"]: (row["mode"], row["type"], oid(row["sha"]))
        for row in result["tree"]
    }
    if len(files) != len(result["tree"]) or result["truncated"] is not False:
        raise ValueError("Truncated or duplicate Git tree entries")
    return oid(result["sha"]), files


def file_at(repository, files, name, read):
    if "/" in name:
        folder, name = name.split("/")
        mode, kind, ref = files[folder]
        if (mode, kind) != ("040000", "tree"):
            raise ValueError("Unexpected directory mode")
        sha, files = tree(repository, ref, read)
        if sha != ref:
            raise ValueError("Unexpected subtree identity")
    mode, kind, ref = files[name]
    if (mode, kind) != ("100644", "blob"):
        raise ValueError("Expected regular file")
    row = read(github(repository) + "/git/blobs/" + ref)
    if (
        row["sha"] != ref
        or row["encoding"] != "base64"
        or not 0 < row["size"] <= 4 * 1024**2
    ):
        raise ValueError("Invalid metadata object")
    value = base64.b64decode("".join(row["content"].splitlines()), validate=True)
    if len(value) != row["size"] or blob_id(value) != ref:
        raise ValueError("Metadata content differs")
    return value


def validate(repo, entry):
    validate_entry(repo.name, entry)
    candidate = entry["plan"]["candidate"]
    if (
        repo.github_repo != "wgross19/" + repo.name
        or repo.image_name != destinations(repo.name)[0]
        or repo.raw.get("public") is not True
        or repo.raw.get("catalog_published") is not True
        or not repo.raw.get("saved_template")
        or not candidate
        or not TAG.fullmatch(candidate["tag"])
        or not SHA.fullmatch(candidate["upstream_sha"])
        or not candidate["history"]
        or candidate["history"][-1]["tag"] != candidate["tag"]
        or any(
            not TAG.fullmatch(item["tag"])
            or not re.fullmatch("[0-9a-f]{64}", item["notes_sha256"] or "")
            for item in candidate["history"]
        )
    ):
        raise ValueError("Invalid release reservation")
    return candidate["tag"] + "-aio.1"


def refresh(repo, entry):
    """Re-evaluate the same Eastern window. A retry cannot pick a newer day."""
    validate(repo, entry)
    plan = entry["plan"]
    start = date.fromisoformat(plan["window_start"])
    end = date.fromisoformat(plan["window_end"])
    fresh = discover(
        repo, datetime.combine(end, time(12), EASTERN), start - timedelta(days=1)
    )
    fresh.update(window_start=start.isoformat(), window_end=end.isoformat())
    if fresh["candidate"] and repo.name == "fastcrw-aio":
        choice = fresh["candidate"]
        choice["tarball_sha256"] = resolve_github_tarball_sha(
            fresh["upstream"], choice["tag"]
        )
    if transaction(fresh) != entry["id"]:
        raise ValueError("Frozen upstream, shipment history or release notes changed")


def upgrade_warning(repo, entry):
    """Keep app-specific precautions ahead of cumulative upstream notes."""
    if repo.name != "gbrain-aio":
        return ""
    lines = [
        (
            "- **Before clicking Update**, pause automatic updates. Check your image, "
            "architecture and storage against the [GBrain upgrade guide]"
            "(https://github.com/wgross19/gbrain-aio/blob/main/docs/upgrading.md). "
            "Stay on your working image if your path is missing or requires assistance."
        ),
    ]
    if repo.publish_platforms == AMD64:
        warning = (
            "- **ARM64** users should pin their working image before replacing the "
            "container. This release and its `latest` tag are AMD64 only."
        )
        if entry["plan"]["previous"][0] == "v0.60.764.0-aio.1":
            # This pin applies only at the first cutover from the manual index.
            # Never interpolate a free-form channel value or suggest a downgrade.
            tag = "sha-17b447a07dae69a60b79d58376404eccccb03086"
            prior = json.loads(
                reviewed_text("docs/legacy-channels.json"), object_pairs_hook=_unique
            ).get(repo.name)
            if (
                not isinstance(prior, dict)
                or prior.get("newest_release") != entry["plan"]["previous"][0]
                or prior.get("source_tag") != tag
                or prior.get("index")
                != "sha256:288757c9063cac947b5e2b8c953ad85c80b7055ba9d557734aeafe7a1bae8250"
                or prior.get("platforms")
                != {
                    "linux/amd64": "sha256:0a6567426e9fc7c5c3a0948973e09d1e3c7f75b8e8b6b015c7dfef4408a90843",
                    "linux/arm64": "sha256:b2ee4b25ad067985eb0fde15d4e1eb06f2b38a59302c3d16832bbad565e9c17a",
                }
            ):
                raise ValueError("GBrain ARM64 recovery pin requires review")
            hub, ghcr = destinations(repo.name)
            warning += (
                f" If you already run the last dual-platform manual image, pin "
                f"`{hub}:{tag}` or `{ghcr}:{tag}`. The ARM64 build of "
                "`v0.60.607.0-aio.1` cannot serve HTTPS."
            )
        lines.append(warning)
    if entry["plan"]["previous"][0] == "v0.60.764.0-aio.1":
        lines.append(
            "- **AMD64 on `v0.60.607.0-aio.1`** requires assisted preparation. "
            "Verify a separate cold copy and prepare its PostgreSQL ownership offline "
            "before upgrading. Never change ownership in place."
        )
    lines.extend(
        [
            (
                "- While the original container is available, verify the source IDs, grants "
                "and writer reservation. Preserve its parent record before removing the "
                "container. Stop if ownership is missing or conflicts."
            ),
            (
                "- Verify a separate restore using the matching old image, PostgreSQL data, "
                "entire GBrain home, Caddy identity, credentials and actual document share "
                "including hidden files and Git history."
            ),
            (
                "- Keep the original embedding model and dimensions. Treat a model change "
                "as a separate migration even when dimensions match."
            ),
        ]
    )
    return "\n".join(lines) + "\n\n"


def notes(repo, entry):
    return (
        upgrade_warning(repo, entry)
        + markdown(entry["plan"]).replace("## ", "### ", 1).strip()
    )


def metadata(repo, entry, original):
    version = validate(repo, entry)
    day = entry["plan"]["window_end"]
    name = repo.name + ".xml"
    log, readme, xml = (
        original[k].decode() for k in ("CHANGELOG.md", "README.md", name)
    )
    if any("\r" in text or "\0" in text for text in (log, readme, xml)):
        raise ValueError("Unexpected file encoding")
    match = re.search(r"^## (.+)$", log, re.MULTILINE)
    if (
        not match
        or not log.startswith("# Changelog\n")
        or not match[1].startswith(entry["plan"]["previous"][0] + " - ")
        or version in log
        or not readme.startswith("# " + repo.name + "\n")
    ):
        raise ValueError("Unknown or stale release metadata")
    body = notes(repo, entry)
    log = (
        log[: match.start()]
        + f"## {version} - {day}\n\n{body}\n\n"
        + log[match.start() :]
    )
    block = (
        f"{START}\n\n## Updating to {version}\n\n"
        f"{upgrade_warning(repo, entry)}"
        f"Read the [cumulative upgrade notes](CHANGELOG.md) before updating. "
        "Save your Unraid template and back up persistent data. "
        "For rollback, restore the matching image and data together.\n\n" + END
    )
    if START in readme or END in readme:
        if (readme.count(START), readme.count(END)) != (1, 1) or readme.index(
            START
        ) >= readme.index(END):
            raise ValueError("Ambiguous README section")
        readme = (
            readme[: readme.index(START)]
            + block
            + readme[readme.index(END) + len(END) :]
        )
    else:
        readme = readme.rstrip() + "\n\n" + block + "\n"
    lines = [f"### {day}", generated_note()]
    for line in body.splitlines():
        if line and not line.startswith("### "):
            lines.append("- " + line.removeprefix("- "))
    changes = encode_for_template("\n".join(lines))
    if xml.count("<Changes>") != 1 or xml.count("</Changes>") != 1:
        raise ValueError("Ambiguous release XML")
    xml, count = re.subn(
        r"<Changes>.*?</Changes>",
        lambda _: "<Changes>" + changes + "</Changes>",
        xml,
        flags=re.DOTALL,
    )
    root = fromstring(xml, forbid_dtd=True)
    if (
        count != 1
        or len(root.findall(".//Changes")) != 1
        or root.findtext("Changes", "").replace("\r", "") != "\n".join(lines)
        or not root.findall("./Config")
        or quality(repo, name, root)
        or saved_template_failures(repo, name, root)
        or _generic_xml_failures(repo, name, root)
    ):
        raise ValueError("Release XML or saved-settings contract failed")
    return {
        "README.md": readme.encode(),
        "CHANGELOG.md": log.encode(),
        name: xml.encode(),
    }


def generate(repo, entry, base, phase, read=http_json):
    validate(repo, entry)
    _, files = tree(repo.github_repo, base, read)

    def raw(name):
        return file_at(repo.github_repo, files, name, read)

    original = raw("Dockerfile")
    planned = update(repo, entry, original)
    if phase == "source":
        edits = {"Dockerfile": planned}
        verify(repo, entry, base, base, original, edits)
        return edits
    if phase != "release" or planned != original:
        raise ValueError("Release does not build on the frozen pair")
    return metadata(
        repo,
        entry,
        {k: raw(k) for k in ("README.md", "CHANGELOG.md", repo.name + ".xml")},
    )


def proposal(repo, entry, base, phase, number, read=http_json, *, merged=False):
    """Reconstruct the entire expected root tree, including unchanged subtrees."""
    if type(number) is not int or number <= 0:
        raise ValueError("Missing proposal")
    root = github(repo.github_repo)
    pr = read(f"{root}/pulls/{number}")
    head = oid(pr["head"]["sha"])
    edits = generate(repo, entry, base, phase, read)
    if (
        pr["number"] != number
        or pr["commits"] != 1
        or pr["draft"] is not False
        or pr["changed_files"] != len(edits)
        or not source.bot(pr["user"])
        or pr["base"]["ref"] != "main"
        or pr["base"]["sha"] != base
        or pr["merged"] is not merged
        or pr["state"] != ("closed" if merged else "open")
        or any(pr[k]["repo"]["full_name"] != repo.github_repo for k in ("base", "head"))
        or head == base
        or (not merged and tip(repo.github_repo, read) != base)
    ):
        raise ValueError("Untrusted PR or stale base")
    commit = read(root + "/commits/" + head)
    signature = commit["commit"]["verification"]
    _, expected = tree(repo.github_repo, base, read)
    tree_id = commit["commit"]["tree"]["sha"]
    sha, actual = tree(repo.github_repo, tree_id, read)
    for name, data in edits.items():
        if expected[name][2] == blob_id(data):
            raise ValueError("Expected release edit missing")
        expected[name] = ("100644", "blob", blob_id(data))
    if (
        commit["sha"] != head
        or not source.bot(commit["author"])
        or commit["committer"]["id"] != 19864447
        or commit["committer"]["login"] != "web-flow"
        or signature["verified"] is not True
        or signature["reason"] != "valid"
        or [p["sha"] for p in commit["parents"]] != [base]
        or sha != tree_id
        or actual != expected
    ):
        raise ValueError("Unexpected signed commit, parent or file content")
    check = source.verified_check(repo, head, "pull_request", read)
    if not merged and (
        read(f"{root}/pulls/{number}")["head"]["sha"] != head
        or tip(repo.github_repo, read) != base
    ):
        raise ValueError("Proposal moved")
    return {
        "repo": repo.github_repo,
        "number": number,
        "base": base,
        "sha": head,
        "transaction": entry["id"],
        "check_id": check["id"],
        "issuer": source.ISSUER,
        "checked_sha": head,
        "status": "success",
        "verified_bot": True,
        "allowed_diff": True,
        "current_base": True,
        "files": {
            name: hashlib.sha256(value).hexdigest() for name, value in edits.items()
        },
    }


def assets(repo, head, read=http_json):
    _, files = tree(repo.github_repo, head, read)
    paths = repo.raw["catalog_assets"]
    icon = {
        "fastcrw-aio": "fastcrw-aio",
        "gbrain-aio": "gbrain",
        "honcho-aio": "honcho",
    }[repo.name]
    xml = repo.name + ".xml"
    if paths != [
        {"source": xml, "target": xml},
        {"source": "assets/app-icon.png", "target": f"icons/{icon}.png"},
    ]:
        raise ValueError("Unexpected catalog paths")
    values = {
        p["target"]: file_at(repo.github_repo, files, p["source"], read) for p in paths
    }
    if not values[f"icons/{icon}.png"].startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Invalid catalog icon")
    return values


def catalog_snapshot(repo, head, read=http_json):
    desired = assets(repo, head, read)
    main = tip(CATALOG, read)
    _, files = tree(CATALOG, main, read)
    result = {
        k: {"before": blob_id(file_at(CATALOG, files, k, read)), "after": blob_id(v)}
        for k, v in desired.items()
    }
    if tip(CATALOG, read) != main:
        raise ValueError("Catalog moved during preflight")
    return result


def collect(repo, entry, base, source_number, release_number, read=http_json):
    """Both switches to main must be contiguous with the reserved base."""
    version = validate(repo, entry)
    head = tip(repo.github_repo, read)
    first = proposal(repo, entry, oid(base), "source", source_number, read, merged=True)
    first = source._merged(repo, first, read, head)
    second = proposal(
        repo, entry, first["merged_sha"], "release", release_number, read, merged=True
    )
    second = source.verify_merge(repo, second, read)
    checks = {p[k] for p in (first, second) for k in ("check_id", "merged_check_id")}
    if (
        len(checks) != 4
        or second["merged_sha"] != head
        or source_number == release_number
        or len({base, first["sha"], first["merged_sha"], second["sha"], head}) != 5
    ):
        raise ValueError("Ambiguous release chain")
    record = {
        "stable": True,
        "trusted_source": True,
        "version": version,
        "source_pr": first,
        "release_pr": second,
        "upstream_sha": entry["plan"]["candidate"]["upstream_sha"],
        "main_sha": head,
        "merged_check_sha": head,
        "release_notes": True,
        "xml_help": True,
        "documentation": True,
        "saved_settings_compatible": True,
        "source_chain_verified": True,
        "catalog_preflight": True,
        "catalog_assets": catalog_snapshot(repo, head, read),
    }
    if (
        tip(repo.github_repo, read) != head
        or decide(repo, record).action != "build_candidate"
    ):
        raise ValueError("Release chain no longer qualifies")
    return record


def preview(repo, entry, read=http_json):
    base = tip(repo.github_repo, read)
    edits = generate(repo, entry, base, "source", read)
    _, files = tree(repo.github_repo, base, read)
    edits.update(
        metadata(
            repo,
            entry,
            {
                k: file_at(repo.github_repo, files, k, read)
                for k in ("README.md", "CHANGELOG.md", repo.name + ".xml")
            },
        )
    )
    # proposal() requires each file to change. A partial reversal must fail
    # before we reserve a replacement that cannot complete both signed PRs.
    if any(files[path][2] == blob_id(data) for path, data in edits.items()):
        raise ValueError("Expected release edit missing")
    catalog_snapshot(repo, base, read)
    if base != tip(repo.github_repo, read):
        raise ValueError("Application main moved")
    return {
        "app": repo.name,
        "base": base,
        "version": validate(repo, entry),
        "plan": entry["id"],
        "cumulative_releases": len(entry["plan"]["candidate"]["history"]),
        "files": {k: hashlib.sha256(data).hexdigest() for k, data in edits.items()},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Read-only release preview. Does not authorize any writes."
    )
    parser.add_argument("journal", type=Path)
    args = parser.parse_args()
    manifest = load_manifest(Path("fleet.yml"))
    entries = json.loads(args.journal.read_text())["apps"]
    print(
        json.dumps(
            [
                preview(manifest.repo(k), entries[k])
                for k in APPS
                if entries[k]["plan"]["candidate"]
            ],
            indent=2,
        )
    )
