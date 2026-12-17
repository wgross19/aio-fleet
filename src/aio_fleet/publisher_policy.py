"""Reviewed public app identities, independent of mutable app or manifest input."""

import json
import os
import re
import subprocess
from pathlib import Path

APPS = ("fastcrw-aio", "gbrain-aio", "honcho-aio")
AUDIT_FAILURE = "Protected channel audit failed: "


def destinations(name):
    if name not in APPS:
        raise ValueError("Unexpected Fleet application")
    return f"dub19/{name}", f"ghcr.io/wgross19/{name}"


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Duplicate channel policy key")
    return data


def _policy_text():
    return reviewed_text("production.json")


def reviewed_text(filename):
    """The control plane reinstalls a wheel before applying upstream actions."""
    if filename not in ("production.json", "docs/legacy-channels.json"):
        raise ValueError("Unknown Fleet policy file")
    module = Path(__file__).resolve()
    if module.parent.parent.name == "src":
        path = module.parents[2] / filename
        if path.parent.is_symlink():
            raise ValueError("Unexpected policy directory")
        if path.is_symlink() or not path.is_file():
            raise ValueError("Expected reviewed Fleet channel policy")
        return path.read_text()

    # Never use the application working directory or a wheel's parent directory
    # for policy. An installed hosted worker reads the original Git object.
    env = os.environ
    sha = env.get("GITHUB_SHA", "")
    root = Path(env.get("GITHUB_WORKSPACE", ""))
    if (
        not root.is_absolute()
        or not re.fullmatch("[a-f0-9]{40}", sha)
        or env.get("GITHUB_REPOSITORY") != "wgross19/aio-fleet"
        or env.get("GITHUB_WORKFLOW_REF")
        != "wgross19/aio-fleet/.github/workflows/control-plane.yml@refs/heads/main"
        or env.get("GITHUB_REF") != "refs/heads/main"
        or env.get("RUNNER_ENVIRONMENT") != "github-hosted"
    ):
        raise ValueError("Use a trusted editable Fleet checkout")

    def git(*args):
        return subprocess.run(
            ["/usr/bin/git", "-C", str(root), *args],
            env={
                "PATH": "/usr/bin:/bin",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_NO_REPLACE_OBJECTS": "1",
            },
            timeout=20,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    if (
        git("rev-parse", "HEAD") != sha
        or git("remote", "get-url", "origin").removesuffix(".git")
        != "https://github.com/wgross19/aio-fleet"
    ):
        raise ValueError("Expected the reviewed Fleet commit")
    return git("show", sha + ":" + filename)


def legacy(name):
    """Always read from the Fleet checkout before starting the old publisher."""
    destinations(name)
    try:
        data = json.loads(_policy_text(), object_pairs_hook=_unique)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise ValueError("Missing or invalid Fleet channel policy") from exc
    if (
        not isinstance(data, dict)
        or type(data.get("schema")) is not int
        or data["schema"] != 1
        or not isinstance(data.get("channels"), dict)
        or set(data["channels"]) != set(APPS)
    ):
        raise ValueError("Invalid Fleet channel policy")
    return data["channels"][name] == {"route": "legacy"}


def protected(name):
    return name in APPS and not legacy(name)


def require_legacy(name):
    if not legacy(name):
        raise ValueError("Legacy publication disabled for this channel")


def protected_image(ref):
    """Match actual registry destinations as well as Fleet's manifest keys."""
    image = ref.strip().lower().split("@", 1)[0]
    if ":" in image.rsplit("/", 1)[-1]:
        image = image.rsplit(":", 1)[0]
    for prefix in ("docker.io/", "index.docker.io/", "registry-1.docker.io/"):
        if image.startswith(prefix):
            image = image[len(prefix) :]
            break
    return next((app for app in APPS if image in destinations(app)), None)


def require_legacy_writer(repo, refs=()):
    """Apply the same cutover to direct CLI writes and to hosted writers."""
    targets = {
        app
        for app in APPS
        if app == repo.name.lower() or repo.github_repo.lower() == "wgross19/" + app
    }
    for image in (repo.raw.get("image_name", ""), *refs):
        app = protected_image(str(image))
        if app:
            targets.add(app)
    for app in sorted(targets):
        require_legacy(app)


def require_cleanup(namespace, repository, tags, *, probe=False):
    """A legacy alpha cleanup must never remove a production release or pin."""
    name = (namespace + "/" + repository).lower()
    app = protected_image(name)
    if app:
        require_legacy(app)
    elif name != "dub19/aio-base":
        return
    if probe:
        if len(tags) != 1 or not re.fullmatch(
            "aio-fleet-preflight-missing-[0-9a-f]{32}", tags[0]
        ):
            raise ValueError("Invalid cleanup probe target")
        return
    if not all(
        re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}", tag)
        and re.search(r"(^|[.-])alpha([.-]|$)", tag)
        for tag in tags
    ):
        raise ValueError("Only alpha tags are eligible for legacy cleanup")


def check_tags(repo, component, tags):
    expected = os.getenv("FLEET_EXPECTED_APP")
    if not expected and not os.getenv("GITHUB_WORKFLOW_REF", "").startswith(
        "wgross19/aio-fleet/.github/workflows/control-plane.yml@"
    ):
        return
    docker, github = destinations(expected)
    require_legacy(expected)
    if (
        repo.name != expected
        or repo.github_repo != "wgross19/" + expected
        or repo.image_name != docker
        or repo.raw.get("public") is not True
        or component != "aio"
        or not tags.dockerhub
        or not tags.ghcr
    ):
        raise ValueError("Unapproved protected publisher target")
    for group, base in ((tags.dockerhub, docker), (tags.ghcr, github)):
        for ref in group:
            if not re.fullmatch(
                re.escape(base) + r":[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}", ref
            ):
                raise ValueError("Unapproved protected image reference")
    if [ref.split(":")[1] for ref in tags.dockerhub] != [
        ref.split(":")[1] for ref in tags.ghcr
    ]:
        raise ValueError("Different registry tag sets")


if __name__ == "__main__":
    require_legacy(os.environ["FLEET_EXPECTED_APP"])
