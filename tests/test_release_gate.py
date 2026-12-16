import base64
from copy import deepcopy

import pytest

from aio_fleet import release_gate as rg
from aio_fleet.promotion import Hold

APP = "fastcrw-aio"
FLEET = "a" * 40
OPERATOR = {"login": "wgross19", "id": rg.OWNER}


def settings():
    return {
        "channels": {APP: {"route": "sealed", "activation": "b" * 64}},
        "attestor": "ssh-ed25519 "
        + base64.b64encode(b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + bytes(32)).decode(),
        "archive": {"policy": "c" * 64, "ingest": 10, "restore": 20},
        "controller": {
            "app": 30,
            "installation": 40,
            "ledger_rule": 50,
            "history_rule": 60,
            "environment": 70,
        },
    }


def inputs():
    env = {
        "GITHUB_SHA": FLEET,
        "GITHUB_RUN_ID": "42",
        "GITHUB_WORKFLOW_REF": f"{rg.REPOSITORY}/{rg.WORKFLOW}@refs/heads/main",
        "GITHUB_REPOSITORY": rg.REPOSITORY,
        "GITHUB_REPOSITORY_ID": str(rg.FLEET_ID),
        "GITHUB_REPOSITORY_OWNER_ID": str(rg.OWNER),
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "RUNNER_ENVIRONMENT": "github-hosted",
        "GITHUB_ACTOR_ID": str(rg.OWNER),
        "GITHUB_ACTOR": "wgross19",
        "GITHUB_TRIGGERING_ACTOR": "wgross19",
        "GITHUB_REF_PROTECTED": "true",
    }
    main = {"object": {"sha": FLEET, "type": "commit"}}
    owner = deepcopy(OPERATOR)
    run = {
        "id": 42,
        "repository": {"id": rg.FLEET_ID},
        "run_attempt": 1,
        "head_sha": FLEET,
        "head_branch": "main",
        "event": "workflow_dispatch",
        "path": rg.WORKFLOW,
        "status": "in_progress",
        "conclusion": None,
        "actor": owner,
        "triggering_actor": owner,
    }
    environment = {
        "name": "registry-publish",
        "id": rg.REGISTRY,
        "can_admins_bypass": False,
        "deployment_branch_policy": {
            "protected_branches": True,
            "custom_branch_policies": False,
        },
        "protection_rules": [
            {
                "type": "required_reviewers",
                "prevent_self_review": False,
                "reviewers": [{"type": "User", "reviewer": deepcopy(owner)}],
            }
        ],
    }
    history = [
        {
            "state": "approved",
            "user": deepcopy(owner),
            "environments": [{"id": rg.REGISTRY, "name": "registry-publish"}],
        }
    ]
    rules = [
        {"ruleset_id": rg.MAIN_RULE, "type": v}
        for v in (
            "deletion",
            "non_fast_forward",
            "pull_request",
            "required_status_checks",
        )
    ]
    ledger = [
        {"ruleset_id": k, "type": v}
        for k, values in [
            (50, ["creation", "update"]),
            (60, ["deletion", "non_fast_forward"]),
        ]
        for v in values
    ]
    for item in rules + ledger:
        item.update(ruleset_source_type="Repository", ruleset_source=rg.REPOSITORY)
    rules[-1]["parameters"] = {
        "strict_required_status_checks_policy": True,
        "required_status_checks": [
            {"context": name, "integration_id": 15368}
            for name in ("infra", "test", "recovery")
        ],
    }
    details = {}
    cfg = settings()["controller"]
    for label, rule in rg.rule_plans(cfg["app"]).items():
        rid = cfg[label]
        details[f"/rulesets/{rid}"] = {
            **rule,
            "id": rid,
            "source": rg.REPOSITORY,
            "source_type": "Repository",
        }
    return env, {
        **details,
        "/git/ref/heads/main": main,
        "/actions/runs/42": run,
        "/environments/registry-publish": environment,
        "/actions/runs/42/approvals": history,
        "/rules/branches/main": rules,
        "/rules/branches/factory-release-" + APP: ledger,
    }


@pytest.mark.parametrize("field", list(inputs()[0].keys()))
def test_foreign_context(field):
    env, _ = inputs()
    env[field] = "999"
    with pytest.raises((Hold, KeyError)):
        rg.check_context(rg.WORKFLOW, env, lambda _: {})


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "unapproved",
        "newer",
        "denied",
        "issuer",
        "user",
        "env",
        "bypass",
        "branches",
        "owner",
        "reviewer",
        "more",
        "self",
        "ref",
        "status",
        "attempt",
        "sha",
        "rules",
        "access",
        "history",
        "issuer-drift",
        "source-drift",
        "not-strict",
        "missing-recovery",
        "fetch",
        "wrong-repository",
        "main",
        "manual",
        "stop",
        "wrong-operation",
        "writer-bypass",
        "history-bypass",
        "extra-branch",
        "inactive",
    ],
)
def test_live_rules_and_approval(monkeypatch, fault):
    doc = settings()
    env, objects = inputs()
    run = objects["/actions/runs/42"]
    gate = objects["/environments/registry-publish"]
    review = gate["protection_rules"][0]
    history = objects["/actions/runs/42/approvals"]
    if fault == "unapproved":
        history.clear()
    elif fault == "newer":
        history.append({**history[0], "state": "rejected"})
    elif fault == "denied":
        history[0]["state"] = "rejected"
    elif fault == "issuer":
        history[0]["environments"][0]["id"] = 3
    elif fault == "user":
        history[0]["user"]["id"] = 3
    elif fault == "env":
        gate["id"] = 3
    elif fault == "bypass":
        gate["can_admins_bypass"] = True
    elif fault == "branches":
        gate["deployment_branch_policy"]["protected_branches"] = False
    elif fault == "owner":
        review["reviewers"][0]["reviewer"]["login"] = "other"
    elif fault == "reviewer":
        review["reviewers"][0]["reviewer"]["id"] = 3
    elif fault == "more":
        review["reviewers"].append(review["reviewers"][0])
    elif fault == "self":
        review["prevent_self_review"] = True
    elif fault == "ref":
        run["head_branch"] = "other"
    elif fault == "status":
        run["status"] = "completed"
    elif fault == "attempt":
        run["run_attempt"] = 2
    elif fault == "sha":
        run["head_sha"] = "0" * 40
    elif fault == "rules":
        objects["/rules/branches/main"].pop()
    elif fault == "access":
        objects["/rules/branches/factory-release-" + APP].pop(1)
    elif fault == "history":
        objects["/rules/branches/factory-release-" + APP].pop()
    elif fault == "issuer-drift":
        objects["/rules/branches/main"][-1]["parameters"]["required_status_checks"][0][
            "integration_id"
        ] = 1
    elif fault == "source-drift":
        objects["/rules/branches/main"][0]["ruleset_source_type"] = "Organization"
    elif fault == "not-strict":
        objects["/rules/branches/main"][-1]["parameters"][
            "strict_required_status_checks_policy"
        ] = False
    elif fault == "missing-recovery":
        objects["/rules/branches/main"][-1]["parameters"][
            "required_status_checks"
        ].pop()
    elif fault == "fetch":
        objects["/rules/branches/factory-release-" + APP][1]["parameters"] = {
            "update_allows_fetch_and_merge": True
        }
    elif fault == "wrong-repository":
        objects["/rules/branches/factory-release-" + APP][1]["ruleset_source"] = "other"
    elif fault == "main":
        objects["/git/ref/heads/main"]["object"]["sha"] = "9" * 40
    elif fault == "writer-bypass":
        objects["/rulesets/50"]["bypass_actors"][0]["actor_id"] = 999
    elif fault == "history-bypass":
        objects["/rulesets/60"]["bypass_actors"] = [{"actor_type": "RepositoryRole"}]
    elif fault == "extra-branch":
        objects["/rulesets/50"]["conditions"]["ref_name"]["include"].append(
            "refs/heads/main"
        )
    elif fault == "inactive":
        objects["/rulesets/60"]["enforcement"] = "evaluate"
    elif fault == "manual":
        doc["channels"][APP]["route"] = "legacy"
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv(
        "FLEET_ACTIVE_POLICY", "" if fault == "stop" else rg.transaction(doc)
    )
    monkeypatch.setattr(rg, "check_root", lambda: None)
    monkeypatch.setattr(rg, "policy", lambda: doc)

    def read(url):
        assert url.startswith("https://api.github.com/repos/wgross19/aio-fleet/")
        return objects[url[len("https://api.github.com/repos/wgross19/aio-fleet") :]]

    def call():
        return rg.gate(
            APP,
            rg.WORKFLOW,
            "restore" if fault == "wrong-operation" else "read",
            approved=True,
            read=read,
        )

    if fault:
        with pytest.raises(Hold):
            call()
    else:
        assert call() == (doc, FLEET, 42)


@pytest.mark.parametrize(
    "fault", ["shared", "legacy", "hold", "old-app", "same-rule", "unset"]
)
def test_no_implicit_activation(fault):
    doc = settings()
    if fault == "shared":
        doc["archive"]["restore"] = rg.REGISTRY
    elif fault in ("legacy", "hold"):
        doc["channels"][APP]["route"] = fault
    elif fault == "old-app":
        doc["controller"]["app"] = 4643060
    elif fault == "same-rule":
        doc["controller"]["history_rule"] = 50
    elif fault == "unset":
        doc["attestor"] = None
    with pytest.raises(Hold):
        rg.enrolled(APP, doc)
