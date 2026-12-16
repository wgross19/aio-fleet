"""Render proposed controls, or inspect Fleet through the owner's GET-only CLI.

Never create resources, fetch private key values or set the activation pin.
GitHub hides ruleset bypass lists from read-only Actions tokens. A missing
field must not be interpreted as proof that no actor has a bypass.
"""

import argparse
import base64
import json
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from aio_fleet import release_gate as gate
from aio_fleet.archive_stack import ROLES
from aio_fleet.hosted_receipts import positive
from aio_fleet.journal import transaction
from aio_fleet.promotion import Hold
from aio_fleet.publisher_policy import APPS
from aio_fleet.release_build import policy
from aio_fleet.release_chain import github, tip
from aio_fleet.sealed_transfer import _unique
from aio_fleet.source_evidence import ISSUER

ROOT = github(gate.REPOSITORY)
LEDGER = "FLEET_LEDGER_PRIVATE_KEY"
ARCHIVE = "FLEET_ARCHIVE_CONFIG"
HUB = {"FLEET_DOCKERHUB_USERNAME", "FLEET_DOCKERHUB_TOKEN"}
PLACEMENT = {
    gate.CONTROL: {LEDGER},
    ROLES["ingest"]: {ARCHIVE},
    ROLES["restore"]: {ARCHIVE},
    ROLES["read"]: {LEDGER, ARCHIVE, *HUB},
}
ISOLATED = set.union(*PLACEMENT.values())
LEGACY_HUB = {
    "DOCKERHUB_PUBLISH_TOKEN",
    "DOCKERHUB_DELETE_TOKEN",
    "DOCKERHUB_TOKEN",
    "DOCKERHUB_USERNAME",
}
EDITOR = {"AIO_FLEET_APP_PRIVATE_KEY", "AIO_FLEET_APP_INSTALLATION_ID"}
CREDENTIAL_NAMES = ISOLATED | LEGACY_HUB | {"AIO_FLEET_APP_PRIVATE_KEY"}
QUEUE = "/actions/workflows/control-plane.yml/runs"
OPEN = ("requested", "queued", "in_progress", "pending", "waiting")


def rule_plans(app_id):
    if positive(app_id) in (ISSUER, 15368):
        raise Hold("Require a dedicated ledger App")
    shared = {
        "target": "branch",
        "enforcement": "active",
        "conditions": {
            "ref_name": {
                "include": ["refs/heads/factory-release-" + name for name in APPS],
                "exclude": [],
            }
        },
    }
    return {
        "ledger_rule": {
            **shared,
            "name": "Fleet release ledger writer",
            "bypass_actors": [
                {
                    "actor_type": "Integration",
                    "actor_id": app_id,
                    "bypass_mode": "always",
                }
            ],
            "rules": [{"type": "creation"}, {"type": "update"}],
        },
        "history_rule": {
            **shared,
            "name": "Preserve Fleet release history",
            "bypass_actors": [],
            "rules": [{"type": "deletion"}, {"type": "non_fast_forward"}],
        },
    }


def environment_plan():
    return {
        "can_admins_bypass": False,
        "prevent_self_review": False,
        "reviewers": [{"type": "User", "id": gate.OWNER}],
        "deployment_branch_policy": {
            "protected_branches": True,
            "custom_branch_policies": False,
        },
    }


def render(app_id, directory):
    rules = rule_plans(app_id)
    entries = {
        **rules,
        **{name: environment_plan() for name in PLACEMENT if name != ROLES["read"]},
    }
    directory.mkdir(mode=0o700)
    for name, data in entries.items():
        with (directory / (name + ".json")).open("x") as target:
            print(json.dumps(data, indent=2, sort_keys=True), file=target)


def get(url):
    base = urlsplit(url)
    if (
        not url.startswith(ROOT)
        or (url != ROOT and not url.startswith(ROOT + "/"))
        or base.fragment
        or ".." in url
        or not re.fullmatch(r"[/A-Za-z0-9_.-]+", base.path)
        or (
            base.query not in ("", "per_page=100")
            and url
            not in {ROOT + QUEUE + f"?status={status}&per_page=100" for status in OPEN}
        )
    ):
        raise Hold("Unexpected owner inspection path")
    endpoint = url.removeprefix("https://api.github.com/")
    cmd = ["gh", "api", "--hostname", "github.com", "--method", "GET", endpoint]
    if base.path.endswith("/variables"):
        # Only the repository pin is needed. Discard all environment values.
        projection = "{total_count,variables:[.variables[]|{name}]}"
        if base.path.endswith("/actions/variables"):
            projection = (
                "{total_count,variables:[.variables[]|{name,value:(if "
                '(.name|ascii_upcase)=="FLEET_ACTIVE_POLICY" then .value else null end)}]}'
            )
        cmd.extend(["--jq", projection])
    result = subprocess.run(cmd, capture_output=True, timeout=45, check=False)
    if result.returncode:
        raise Hold("Owner read failed. Check repository administration access.")
    return json.loads(result.stdout, object_pairs_hook=_unique)


def page(read, path, key):
    result = read(ROOT + path + "?per_page=100")
    if not isinstance(result, dict):
        raise Hold("Incomplete configuration inspection")
    entries = result.get(key)
    if (
        not isinstance(entries, list)
        or type(result.get("total_count")) is not int
        or len(entries) != result["total_count"]
    ):
        raise Hold("Incomplete configuration inspection")
    indexed = {}
    seen = set()
    for entry in entries:
        name = entry.get("name") if isinstance(entry, dict) else None
        if not isinstance(name, str) or not name or name.upper() in seen:
            raise Hold("Incomplete configuration inspection")
        seen.add(name.upper())
        indexed[name if key == "environments" else name.upper()] = entry
    return indexed


def validate_rule(live, expected, identifier):
    if (
        live["id"] != identifier
        or live.get("source") != gate.REPOSITORY
        or live.get("source_type") != "Repository"
        or live["target"] != "branch"
        or live["enforcement"] != "active"
        or live.get("bypass_actors") != expected["bypass_actors"]
        or set(live["conditions"]) != {"ref_name"}
        or live["conditions"]["ref_name"].get("exclude") != []
        or sorted(live["conditions"]["ref_name"]["include"])
        != sorted(expected["conditions"]["ref_name"]["include"])
        or sorted(r["type"] for r in live["rules"])
        != sorted(r["type"] for r in expected["rules"])
        or any(
            r.get("parameters", {}).get("update_allows_fetch_and_merge", False)
            is not False
            for r in live["rules"]
        )
    ):
        raise Hold("Missing or different owner ruleset, bypass or ref restrictions")


def verify_identity(read):
    repo = read(ROOT)
    if (
        repo["full_name"] != gate.REPOSITORY
        or repo["id"] != gate.FLEET_ID
        or repo["owner"]["id"] != gate.OWNER
        or repo["owner"]["type"] != "User"
        or repo["default_branch"] != "main"
        or repo["permissions"].get("admin") is not True
    ):
        raise Hold("Run as the repository administrator against Fleet main")
    gate.main_rules(read)
    doc = read(ROOT + "/rulesets/" + str(gate.MAIN_RULE))
    validate_rule(
        doc,
        {
            "bypass_actors": [],
            "conditions": {"ref_name": {"include": ["refs/heads/main"]}},
            "rules": [
                {"type": k}
                for k in (
                    "non_fast_forward",
                    "deletion",
                    "pull_request",
                    "required_status_checks",
                )
            ],
        },
        gate.MAIN_RULE,
    )
    identity = read(ROOT + "/actions/oidc/customization/sub")
    if (
        identity.get("use_default") is not True
        or identity.get("use_immutable_subject") is not True
        or identity.get("include_claim_keys")
    ):
        raise Hold("Reviewed OIDC subject format changed")


def legacy_queue(read, main):
    """Inventory only the old control-plane workflow, never this controller.

    An old or unidentified run may not have expanded its publisher matrix
    yet. A current-main poll still has to pass the active channel policy.
    Unknown active publisher names cannot establish channel isolation.
    """
    pending = dict.fromkeys(APPS, 0)

    def rows(url, key):
        result = read(ROOT + url + "per_page=100")
        items = result.get(key) if isinstance(result, dict) else None
        if (
            not isinstance(items, list)
            or type(result.get("total_count")) is not int
            or result["total_count"] != len(items)
            or any(not isinstance(row, dict) for row in items)
        ):
            raise Hold("Cannot prove old writers drained")
        return items

    observed = set()
    for status in OPEN:
        for row in rows(QUEUE + "?status=" + status + "&", "workflow_runs"):
            if row.get("path") != ".github/workflows/control-plane.yml":
                raise Hold("Unexpected publisher queue")
            run = positive(row.get("id"))
            if run in observed:
                raise Hold("Cannot prove old writers drained while queue changes")
            observed.add(run)
            jobs = rows(f"/actions/runs/{run}/jobs?", "jobs")
            old = not main or row.get("head_sha") != main
            recognized = False
            for job in jobs:
                if job.get("status") == "completed":
                    continue
                name = job.get("name")
                if (
                    not isinstance(name, str)
                    or not name
                    or job.get("status") not in OPEN
                ):
                    raise Hold("Cannot prove old writers drained")
                if "publish" not in name.lower():
                    continue
                match = re.fullmatch(
                    r"(?:manual|poll)-registry-publish \(([^ /]+) / .+\)", name
                )
                if not match or match[1] not in pending:
                    raise Hold("Competing publisher has an ambiguous target")
                recognized = True
                pending[match[1]] += 1
            if (
                old
                and not recognized
                and (not jobs or any(job["status"] != "completed" for job in jobs))
            ):
                raise Hold("Cannot prove old writers drained before matrix expansion")
    return pending


def inspect(doc, read=get):
    main = tip(gate.REPOSITORY, read)
    verify_identity(read)
    remote = read(ROOT + "/contents/production.json")
    if (
        remote["type"] != "file"
        or remote["encoding"] != "base64"
        or json.loads(base64.b64decode(remote["content"]), object_pairs_hook=_unique)
        != doc
    ):
        raise Hold("Local channel policy differs from Fleet main")
    config = doc["controller"]
    archive = doc["archive"]
    issues = []
    if config:
        if not positive(config["installation"]):
            raise Hold("Missing controller installation")
        for key, expected in rule_plans(config["app"]).items():
            rid = positive(config[key])
            validate_rule(read(ROOT + "/rulesets/" + str(rid)), expected, rid)
        for app in APPS:
            gate.rules(app, doc, read)
    else:
        issues.append("ledger-controller-unconfigured")
    if not archive:
        issues.append("archive-unconfigured")
    if not doc["attestor"]:
        issues.append("attestor-unconfigured")
    else:
        gate.check_key(doc["attestor"])
    local = gate.single_host(doc)
    if (
        archive
        and not local
        and (
            set(archive) != {"ingest", "restore", "policy"}
            or not re.fullmatch("[0-9a-f]{64}", archive["policy"])
        )
    ):
        raise Hold("Invalid archive configuration")
    identifiers = {ROLES["read"]: gate.REGISTRY}
    if config:
        identifiers[gate.CONTROL] = positive(config["environment"])
    if archive:
        identifiers.update(
            {ROLES[k]: positive(archive[k]) for k in ("ingest", "restore")}
        )
    if len(set(identifiers.values())) != len(identifiers):
        raise Hold("Shared deployment environment")
    repo_secrets = page(read, "/actions/secrets", "secrets")
    if ISOLATED & repo_secrets.keys():
        raise Hold("Protected credential found at repository scope")
    variables = page(read, "/actions/variables", "variables")
    if CREDENTIAL_NAMES & variables.keys():
        raise Hold("Sensitive configuration found in Actions variables")
    active = variables.get("FLEET_ACTIVE_POLICY", {}).get("value")
    if active and active != transaction(doc):
        raise Hold("Active pin differs from reviewed policy")
    environments = page(read, "/environments", "environments")
    results = {}
    legacy_present = not LEGACY_HUB.isdisjoint(repo_secrets)
    editor_names = EDITOR & repo_secrets.keys()
    for name, item in environments.items():
        if not re.fullmatch("[A-Za-z0-9_.-]{1,128}", name) or ".." in name:
            raise Hold("Unexpected environment name. Review placement manually")
        scope = "/environments/" + name
        secrets = page(read, scope + "/secrets", "secrets")
        legacy_present |= not LEGACY_HUB.isdisjoint(secrets)
        editor = EDITOR & secrets.keys()
        if editor and (name != gate.CONTROL or editor_names):
            raise Hold("Unexpected editor identity override")
        if name == gate.CONTROL:
            editor_names.update(editor)
        assigned = ISOLATED & secrets.keys()
        if assigned - PLACEMENT.get(name, set()):
            raise Hold("Unexpected environment credential placement")
        overrides = page(read, scope + "/variables", "variables")
        if (CREDENTIAL_NAMES | {"FLEET_ACTIVE_POLICY"}) & overrides.keys():
            raise Hold("Unexpected environment variable override")
        if name not in PLACEMENT:
            continue
        identifier = positive(item["id"])
        if identifier != identifiers.get(name, identifier):
            raise Hold("Unexpected environment ID")
        gate.environment(name, identifier, read=read)
        if local and ARCHIVE in assigned:
            raise Hold("Remove cloud configuration before adopting local storage")
        required = PLACEMENT[name] - ({ARCHIVE} if local else set())
        missing = sorted(required - assigned)
        if missing:
            issues.append("missing-protected-configuration/" + name)
        results[name] = {
            "id": identifier,
            "approved_gate": True,
            "missing_names": missing,
            "expected_names_present": sorted(assigned),
        }
    for name in sorted(PLACEMENT.keys() - results.keys()):
        issues.append("missing-environment/" + name)
    if ROLES["read"] not in results:
        raise Hold("Existing publishing environment missing")
    if legacy_present:
        issues.append("legacy-docker-credentials-still-present")
    if editor_names != EDITOR:
        issues.append("editor-identity-unconfigured")
    routes = {app: doc["channels"][app]["route"] for app in APPS}
    for app, route in routes.items():
        if route == "sealed":
            gate.enrolled(app, doc)
    if active and "sealed" not in routes.values():
        raise Hold("Unexpected activation pin without a sealed channel")
    if not active and "sealed" in routes.values():
        issues.append("sealed-policy-not-activated")
    try:
        queue = legacy_queue(read, main)
    except Hold:
        queue = None
        issues.append("legacy-publisher-drain-unverified")
    else:
        for app, count in queue.items():
            if count:
                issues.append("legacy-publisher-pending/" + app)
    if tip(gate.REPOSITORY, read) != main:
        raise Hold("Fleet main moved during inspection")
    return {
        "main": main,
        "main_rule": gate.MAIN_RULE,
        "main_no_bypass": True,
        "immutable_subject": True,
        "environments": results,
        "policy": transaction(doc),
        "pin_matches": bool(active),
        "routes": routes,
        "pending_legacy_publishers": queue,
        "registry_write_access": "untested",
        "configuration_findings": issues,
        "scope": "owner-inspection-only",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="command", required=True)
    plan = modes.add_parser("plan")
    plan.add_argument("app_id", type=int)
    plan.add_argument("directory", type=Path)
    modes.add_parser("inspect")
    args = parser.parse_args()
    if args.command == "plan":
        render(args.app_id, args.directory)
    else:
        print(json.dumps(inspect(policy()), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
