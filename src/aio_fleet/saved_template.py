"""Compare the public XML interface with the last released Fleet baseline.

No host paths, credentials or field values belong in the baseline. A static
match is necessary but cannot establish that an old installation will start.
"""

from __future__ import annotations

from xml.etree.ElementTree import Element  # nosec B405

from aio_fleet.manifest import RepoConfig


def interface(root: Element) -> dict[str, set[str]]:
    """Read both Config and legacy Data/Networking entries without host values."""
    result: dict[str, set[str]] = {
        "paths": set(),
        "ports": set(),
        "variables": set(),
        "masked": set(),
        "required": set(),
    }
    # Unraid only consumes these legacy sections on pre-v2 templates.
    legacy = root.get("version") != "2"
    for volume in root.findall("./Data/Volume") if legacy else ():
        path = (volume.findtext("ContainerDir") or "").strip()
        mode = (volume.findtext("Mode") or "rw").strip()
        result["paths"].add(f"{path}:{mode}")
    for port in root.findall("./Networking/Publish/Port") if legacy else ():
        target = (port.findtext("ContainerPort") or "").strip()
        mode = (port.findtext("Protocol") or "tcp").strip()
        result["ports"].add(f"{target}:{mode}")
    for config in root.findall("./Config"):
        target = config.get("Target", "").strip()
        kind = config.get("Type", "")
        mode = config.get("Mode", "").strip()
        if kind == "Path":
            result["paths"].add(f"{target}:{mode or 'rw'}")
        elif kind == "Port":
            result["ports"].add(f"{target}:{mode or 'tcp'}")
        elif kind == "Variable":
            result["variables"].add(target)
            if config.get("Mask", "").lower() == "true":
                result["masked"].add(target)
        if config.get("Required", "").lower() == "true":
            result["required"].add(f"{kind}:{target}")
    return result


def saved_template_failures(repo: RepoConfig, source: str, root: Element) -> list[str]:
    if "saved_template" not in repo.raw:
        return []
    baseline = repo.raw["saved_template"]
    prefix = f"{repo.name}: {source} saved template"
    actual = interface(root)
    if not isinstance(baseline, dict) or set(baseline) != set(actual):
        return [f"{prefix} baseline has missing or unknown fields"]
    failures = []
    if repo.name == "fastcrw-aio":
        # The old string fields are incompatible with the array parser. Even
        # optional inputs can carry their old defaults when a user recreates.
        for key in ("CRW_SEARCH__GITHUB_ENGINES", "CRW_SEARCH__RESEARCH_ENGINES"):
            if key in actual["variables"]:
                failures.append(f"{prefix} remove obsolete engine field {key}")
        if "CRW_SERVER__PORT" in actual["variables"]:
            failures.append(
                f"{prefix} remove CRW_SERVER__PORT and keep the internal health port at 3000. Change only the host port"
            )
    if (root.findtext("Repository") or "").strip() not in {
        repo.image_name,
        f"{repo.image_name}:latest",
    }:
        failures.append(f"{prefix} no longer tracks the stable image")
    for key, found in actual.items():
        values = baseline[key]
        if not isinstance(values, list) or not all(
            isinstance(v, str) and v for v in values
        ):
            failures.append(f"{prefix} invalid {key} baseline")
            continue
        expected = set(values)
        # Relaxing an input is fine. Requiring one breaks older installations.
        if key == "required":
            if added := sorted(found - expected):
                failures.append(f"{prefix} newly required inputs: {', '.join(added)}")
        elif missing := sorted(expected - found):
            failures.append(f"{prefix} lost {key}: {', '.join(missing)}")

    # A saved read-only mapping must not silently acquire a writable duplicate.
    modes: dict[str, set[str]] = {}
    for entry in actual["paths"]:
        path, _, mode = entry.rpartition(":")
        modes.setdefault(path, set()).add(mode)
    for path, access in modes.items():
        if len(access) > 1:
            failures.append(f"{prefix} conflicting modes for Path {path}")
    return failures
