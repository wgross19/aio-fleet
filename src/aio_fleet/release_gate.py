"""Trusted workflow identity, enrollment and live environment gate for Fleet."""

import json
import os
import re
import subprocess
from pathlib import Path

from aio_fleet import nas_archive as nas
from aio_fleet.archive_stack import ROLES, role_name, validate
from aio_fleet.field_evidence import check_key
from aio_fleet.hosted_receipts import FLEET_ID, OWNER, positive
from aio_fleet.journal import transaction
from aio_fleet.promotion import Hold
from aio_fleet.public_release import SHA
from aio_fleet.publisher_policy import APPS
from aio_fleet.release_build import policy
from aio_fleet.release_chain import github, tip
from aio_fleet.release_owner import REPOSITORY, WORKFLOW
from aio_fleet.sealed_transfer import _unique
from aio_fleet.source_evidence import ISSUER
from aio_fleet.upstream import http_json

ARCHIVE = ".github/workflows/archive-release.yml"
NAS_ARCHIVE = ".github/workflows/nas-receipt.yml"
SMOKE = ".github/workflows/release-smoke.yml"
READINESS = ".github/workflows/registry-readiness.yml"
BASE_ENROLLMENT = ".github/workflows/base-enrollment.yml"
DRILL = ".github/workflows/archive-drill.yml"
REGISTRY = 20148459623
MAIN_RULE = 29607968
CONTROL = "release-control"


def single_host(doc):
    """Select only a fully specified local policy. Never infer it from a missing cloud secret."""
    archive = doc.get("archive")
    if not archive:
        return False
    if (
        not ({"kind", "recovery_key"} & archive.keys())
        and archive.get("policy") != nas.FINGERPRINT
    ):
        return False
    if (
        set(archive) != {"kind", "recovery_key", "ingest", "restore", "policy"}
        or archive["kind"] != nas.ORIGIN
        or archive["policy"] != nas.FINGERPRINT
        or check_key(archive["recovery_key"]) == check_key(doc["attestor"])
    ):
        raise Hold("Invalid single-host archive policy")
    return True


def enrolled(app, doc):
    if app not in APPS or doc["channels"][app]["route"] != "sealed":
        raise Hold("This channel is not enabled for production")
    row = doc["channels"][app]
    archive = doc["archive"]
    controller = doc["controller"]
    if (
        set(row) != {"route", "activation"}
        or not re.fullmatch("[0-9a-f]{64}", row["activation"])
        or not archive
        or not controller
        or not re.fullmatch("[0-9a-f]{64}", archive["policy"])
        or (not single_host(doc) and set(archive) != {"policy", "ingest", "restore"})
        or set(controller)
        != {"app", "installation", "environment", "ledger_rule", "history_rule"}
        or len(
            {
                positive(archive["ingest"]),
                positive(archive["restore"]),
                positive(controller["environment"]),
                REGISTRY,
            }
        )
        != 4
        or len(
            {
                MAIN_RULE,
                positive(controller["ledger_rule"]),
                positive(controller["history_rule"]),
            }
        )
        != 3
        or positive(controller["app"]) in (ISSUER, 15368)
        or not positive(controller["installation"])
    ):
        raise Hold("Incomplete reviewed release enrollment")
    check_key(doc["attestor"])


def environment(name, identifier, run=None, read=http_json):
    """Check the exact environment before requesting approval and before writes."""
    root = github(REPOSITORY)
    env = read(root + "/environments/" + name)
    reviews = [r for r in env["protection_rules"] if r["type"] == "required_reviewers"]
    if (
        env["name"] != name
        or env["id"] != identifier
        or env["can_admins_bypass"] is not False
        or env["deployment_branch_policy"]
        != {"protected_branches": True, "custom_branch_policies": False}
        or len(reviews) != 1
        or reviews[0]["prevent_self_review"] is not False
        or [
            (r["type"], r["reviewer"]["id"], r["reviewer"]["login"])
            for r in reviews[0]["reviewers"]
        ]
        != [("User", OWNER, "wgross19")]
    ):
        raise Hold("Publishing environment or required owner changed")
    if run is not None:
        decisions = [
            r
            for r in read(f"{root}/actions/runs/{positive(run)}/approvals")
            if any(
                e["name"] == name and e["id"] == identifier for e in r["environments"]
            )
        ]
        if (
            len(decisions) != 1
            or decisions[0]["state"] != "approved"
            or decisions[0]["user"]["id"] != OWNER
            or decisions[0]["user"]["login"] != "wgross19"
        ):
            raise Hold("Expected independent environment approval")


def _effective(rows, identifier, expected):
    included = [x for x in rows if x["ruleset_id"] == identifier]
    if (
        any(
            x.get("ruleset_source_type") != "Repository"
            or x.get("ruleset_source") != REPOSITORY
            for x in included
        )
        or len(included) != len(expected)
        or {x["type"] for x in included} != expected
    ):
        raise Hold("Required protected branch rules changed")
    return {x["type"]: x.get("parameters", {}) for x in included}


def main_rules(read=http_json):
    data = _effective(
        read(github(REPOSITORY) + "/rules/branches/main"),
        MAIN_RULE,
        {"deletion", "non_fast_forward", "pull_request", "required_status_checks"},
    )
    settings = data["required_status_checks"]
    checks = settings.get("required_status_checks", [])
    if (
        settings.get("strict_required_status_checks_policy") is not True
        or settings.get("do_not_enforce_on_create", False) is not False
        or len(checks) != 3
        or {(c.get("context"), c.get("integration_id")) for c in checks}
        != {(name, 15368) for name in ("test", "infra", "recovery")}
    ):
        raise Hold("Fleet main check issuer, context or strictness changed")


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


def validate_rule(live, expected, identifier, *, owner=True):
    """Require owner-visible bypasses at setup. Reject visible drift at runtime."""
    if (
        live["id"] != identifier
        or live.get("source") != REPOSITORY
        or live.get("source_type") != "Repository"
        or live["target"] != "branch"
        or live["enforcement"] != "active"
        or (
            (owner or "bypass_actors" in live)
            and live.get("bypass_actors") != expected["bypass_actors"]
        )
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


def ledger_details(config, read, *, owner):
    for key, expected in rule_plans(config["app"]).items():
        rid = positive(config[key])
        live = read(github(REPOSITORY) + "/rulesets/" + str(rid))
        validate_rule(live, expected, rid, owner=owner)


def rules(app, doc, read=http_json):
    if app not in APPS:
        raise Hold("Unknown release branch")
    main_rules(read)
    rows = read(github(REPOSITORY) + "/rules/branches/factory-release-" + app)
    cfg = doc["controller"]
    writes = _effective(rows, cfg["ledger_rule"], {"creation", "update"})
    _effective(rows, cfg["history_rule"], {"deletion", "non_fast_forward"})
    if writes["update"].get("update_allows_fetch_and_merge", False) is not False:
        raise Hold("Ledger update exception")


def check_context(workflow, env, read=http_json):
    fleet = env["GITHUB_SHA"]
    run = positive(int(env["GITHUB_RUN_ID"]))
    if (
        workflow
        not in (
            ARCHIVE,
            NAS_ARCHIVE,
            WORKFLOW,
            SMOKE,
            READINESS,
            DRILL,
            BASE_ENROLLMENT,
        )
        or not SHA.fullmatch(fleet)
        or env["GITHUB_WORKFLOW_REF"] != f"{REPOSITORY}/{workflow}@refs/heads/main"
        or env["GITHUB_REPOSITORY"] != REPOSITORY
        or env["GITHUB_REPOSITORY_ID"] != str(FLEET_ID)
        or env["GITHUB_REPOSITORY_OWNER_ID"] != str(OWNER)
        or env["GITHUB_RUN_ATTEMPT"] != "1"
        or env["GITHUB_REF"] != "refs/heads/main"
        or env["GITHUB_EVENT_NAME"] != "workflow_dispatch"
        or env["RUNNER_ENVIRONMENT"] != "github-hosted"
        or env["GITHUB_ACTOR_ID"] != str(OWNER)
        or env["GITHUB_ACTOR"] != "wgross19"
        or env["GITHUB_TRIGGERING_ACTOR"] != "wgross19"
        or env["GITHUB_REF_PROTECTED"] != "true"
    ):
        raise Hold("Unexpected workflow or runner identity")
    current = read(github(REPOSITORY) + f"/actions/runs/{run}")
    if (
        current["id"] != run
        or current["repository"]["id"] != FLEET_ID
        or current["run_attempt"] != 1
        or current["head_sha"] != fleet
        or current["head_branch"] != "main"
        or current["event"] != "workflow_dispatch"
        or current["path"] != workflow
        or current["status"] != "in_progress"
        or current["conclusion"] is not None
        or current["actor"]["id"] != OWNER
        or current["triggering_actor"]["id"] != OWNER
        or tip(REPOSITORY, read) != fleet
    ):
        raise Hold("Publisher is not running on current main")
    return fleet, run


def check_root():
    def git(*args):
        return subprocess.run(
            ["git", *args],
            capture_output=True,
            text=True,
            check=True,
            timeout=20,
            env={
                "PATH": "/usr/bin:/bin",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": "/dev/null",
                "GIT_TERMINAL_PROMPT": "0",
            },
        ).stdout.strip()

    if (
        git("rev-parse", "HEAD") != os.environ["GITHUB_SHA"]
        or git("status", "--porcelain", "--untracked-files=no")
        or git("remote", "get-url", "origin").removesuffix(".git")
        != "https://github.com/" + REPOSITORY
        or git("remote", "get-url", "--push", "origin").removesuffix(".git")
        != "https://github.com/" + REPOSITORY
    ):
        raise Hold("Unexpected publisher checkout")


def gate(app, workflow, purpose, *, approved=False, read=http_json):
    doc = policy()
    enrolled(app, doc)
    archive_workflow = NAS_ARCHIVE if single_host(doc) else ARCHIVE
    allowed = {
        archive_workflow: {"ingest", "restore"},
        WORKFLOW: {"control", "read"},
        SMOKE: {"read"},
    }
    if (
        os.environ.get("FLEET_ACTIVE_POLICY") != transaction(doc)
        or purpose not in allowed.get(workflow, set())
        or (workflow == SMOKE and approved)
    ):
        raise Hold("Release policy is inactive or changed")
    check_root()
    fleet, run = check_context(workflow, os.environ, read)
    rules(app, doc, read)
    ledger_details(doc["controller"], read, owner=False)
    name = CONTROL if purpose == "control" else ROLES[purpose]
    identifier = {
        "control": doc["controller"]["environment"],
        "read": REGISTRY,
        "ingest": doc["archive"]["ingest"],
        "restore": doc["archive"]["restore"],
    }[purpose]
    environment(name, identifier, run if approved else None, read)
    return doc, fleet, run


def cloud_target(doc, purpose, *, export=False):
    if single_host(doc):
        raise Hold("Cloud access is disabled for the local archive")
    config = json.loads(os.environ["FLEET_ARCHIVE_CONFIG"], object_pairs_hook=_unique)
    if purpose not in ROLES or validate(config) != doc["archive"]["policy"]:
        raise Hold("Unknown archive target")
    target = config["backup" if purpose == "restore" else "primary"]
    if export:
        print("::add-mask::" + target["account"])
        print("::add-mask::" + target["bucket"])
        with Path(os.environ["GITHUB_OUTPUT"]).open("a") as f:
            print("account=" + target["account"], file=f)
            print("region=" + target["region"], file=f)
            print(
                "role=arn:aws:iam::"
                + target["account"]
                + ":role/"
                + role_name(purpose),
                file=f,
            )
    return config
