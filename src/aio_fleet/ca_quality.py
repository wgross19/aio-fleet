"""Fail closed when published XML cannot describe a safe installation."""

import re

SENSITIVE = re.compile(r"(?:^|_)(PASSWORD|SECRET|API_KEYS?|TOKEN|PRIVATE_KEY)$")
OPTIONAL_DEFAULTS = {
    "AIO_GENERATE_SECRETS": "true|false",
    "AIO_BACKUP_ENABLED": "false|true",
    "AIO_BACKUP_DAILY": "7",
    "AIO_BACKUP_WEEKLY": "4",
    "/backups": "",
}


def quality(repo, source, root):
    if "saved_template" not in repo.raw:
        return []
    errors = []
    seen = set()
    for field in root.findall("./Config"):
        target = field.get("Target", "").strip()
        kind = field.get("Type", "")
        key = (kind, target, field.get("Mode", "") if kind == "Port" else "")
        default = field.get("Default", "")
        value = field.text or ""
        label = f"{repo.name} {source} {kind} {target}"
        if not target or key in seen:
            errors.append(label + " has a missing or duplicate target")
        seen.add(key)
        if (
            not field.get("Name", "").strip()
            or len(field.get("Description", "").split()) < 3
        ):
            errors.append(label + " needs a display name and explanatory help")
        if value != default.split("|")[0]:
            errors.append(label + " has inconsistent selected and default values")
        if kind == "Variable" and SENSITIVE.search(target):
            if field.get("Mask") != "true":
                errors.append(label + " must be masked")
            if default and (repo.name, target, default) != (
                "honcho-aio",
                "OLLAMA_API_KEY",
                "ollama",
            ):
                errors.append(label + " must not include a credential")
        if target in OPTIONAL_DEFAULTS and (
            default != OPTIONAL_DEFAULTS[target] or field.get("Required") != "false"
        ):
            errors.append(label + " changed its optional install contract")
    return errors
