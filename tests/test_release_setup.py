import base64
import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_release_gate import APP, FLEET, inputs, settings

from aio_fleet import release_setup as setup
from aio_fleet.journal import transaction
from aio_fleet.promotion import Hold


def page(key, rows):
    return {key: rows, "total_count": len(rows)}


def config():
    doc = settings()
    doc["schema"] = 1
    for name in setup.APPS:
        doc["channels"].setdefault(name, {"route": "legacy"})
    return doc


def fixture(doc):
    _, data = inputs()
    gate = setup.gate
    data[""] = {
        "full_name": gate.REPOSITORY,
        "id": gate.FLEET_ID,
        "owner": {"id": gate.OWNER, "type": "User"},
        "default_branch": "main",
        "permissions": {"admin": True},
    }
    data["/actions/oidc/customization/sub"] = {
        "use_default": True,
        "use_immutable_subject": True,
    }
    data["/contents/production.json"] = {
        "encoding": "base64",
        "type": "file",
        "content": base64.b64encode(json.dumps(doc).encode()).decode(),
    }
    shared = {
        "source": gate.REPOSITORY,
        "target": "branch",
        "source_type": "Repository",
        "enforcement": "active",
    }
    data["/rulesets/" + str(gate.MAIN_RULE)] = {
        **shared,
        "id": gate.MAIN_RULE,
        "bypass_actors": [],
        "conditions": {"ref_name": {"include": ["refs/heads/main"], "exclude": []}},
        "rules": data["/rules/branches/main"],
    }
    if doc["controller"]:
        controller = doc["controller"]
        for name, rule in setup.rule_plans(controller["app"]).items():
            key = controller[name]
            data[f"/rulesets/{key}"] = {**rule, **shared, "id": key}
        for a in setup.APPS:
            data["/rules/branches/factory-release-" + a] = data[
                "/rules/branches/factory-release-" + APP
            ]
    data["/actions/secrets?per_page=100"] = page(
        "secrets",
        [
            {"name": name}
            for name in ("AIO_FLEET_APP_PRIVATE_KEY", "AIO_FLEET_APP_INSTALLATION_ID")
        ],
    )
    data["/actions/variables?per_page=100"] = page(
        "variables", [{"name": "FLEET_ACTIVE_POLICY", "value": transaction(doc)}]
    )
    rows = []
    defaults = data["/environments/registry-publish"]
    for name, key in (
        ("release-control", 70),
        ("archive-ingest", 10),
        ("archive-recovery", 20),
        ("registry-publish", gate.REGISTRY),
    ):
        rows.append({"name": name, "id": key})
        root = "/environments/" + name
        data[root] = {**deepcopy(defaults), "id": key, "name": name}
        data[root + "/secrets?per_page=100"] = page(
            "secrets", [{"name": s} for s in sorted(setup.PLACEMENT[name])]
        )
        data[root + "/variables?per_page=100"] = page("variables", [])
    data["/environments?per_page=100"] = page("environments", rows)
    return data


def inspect(doc, data):
    def read(url):
        assert url.startswith(setup.ROOT)
        return data[url[len(setup.ROOT) :]]

    return setup.inspect(doc, read)


def test_local_plan_is_data_only(tmp_path, monkeypatch):
    monkeypatch.setattr(setup.subprocess, "run", lambda *a, **k: pytest.fail("network"))
    dest = tmp_path / "plan"
    setup.render(991122, dest)
    files = {p.stem: json.loads(p.read_text()) for p in dest.glob("*.json")}
    assert set(files) == {
        "release-control",
        "archive-ingest",
        "archive-recovery",
        "ledger_rule",
        "history_rule",
    }
    assert files["ledger_rule"]["bypass_actors"] == [
        {"actor_type": "Integration", "actor_id": 991122, "bypass_mode": "always"}
    ]
    assert files["history_rule"]["bypass_actors"] == []
    for name in ("ledger_rule", "history_rule"):
        assert set(files[name]["conditions"]["ref_name"]["include"]) == {
            "refs/heads/factory-release-" + app for app in setup.APPS
        }
    assert not files["release-control"]["can_admins_bypass"]
    assert not files["release-control"]["prevent_self_review"]
    assert files["release-control"]["reviewers"] == [
        {"type": "User", "id": setup.gate.OWNER}
    ]
    with pytest.raises(FileExistsError):
        setup.render(991122, dest)
    for app in (0, True, "201", setup.ISSUER, 15368):
        with pytest.raises(Hold):
            setup.rule_plans(app)


@pytest.mark.parametrize(
    "fault",
    [
        "main-bypass",
        "hidden",
        "wrong-writer",
        "force",
        "scope",
        "oidc",
        "not-owner",
        "repo-secret",
        "other-env",
        "override",
        "public-config",
        "missing-page",
        "different-pin",
        "approval",
        "wrong-id",
        "policy",
        "duplicate",
        None,
    ],
)
def test_full_owner_snapshot(fault):
    doc = config()
    data = fixture(doc)
    ledger = data["/rulesets/50"]
    env = "/environments/registry-publish"
    path = "/actions/variables?per_page=100"
    if fault == "main-bypass":
        data[f"/rulesets/{setup.gate.MAIN_RULE}"]["bypass_actors"] = [{}]
    if fault == "hidden":
        del ledger["bypass_actors"]
    if fault == "wrong-writer":
        ledger["bypass_actors"][0]["actor_id"] = setup.ISSUER
    if fault == "force":
        data["/rulesets/60"]["bypass_actors"] = ledger["bypass_actors"]
    if fault == "scope":
        ledger["conditions"]["ref_name"]["include"].append("refs/heads/main")
    if fault == "oidc":
        data["/actions/oidc/customization/sub"]["use_immutable_subject"] = False
    if fault == "not-owner":
        data[""]["permissions"]["admin"] = False
    if fault == "repo-secret":
        data["/actions/secrets?per_page=100"] = page(
            "secrets", [{"name": setup.LEDGER}]
        )
    if fault == "other-env":
        data["/environments/archive-ingest/secrets?per_page=100"] = page(
            "secrets", [{"name": setup.LEDGER}]
        )
    if fault == "override":
        data[env + "/variables?per_page=100"] = data[path]
    if fault == "public-config":
        data[path] = page("variables", [{"name": setup.ARCHIVE}])
    if fault == "missing-page":
        data[path]["total_count"] = 101
    if fault == "different-pin":
        data[path]["variables"][0]["value"] = "other"
    if fault == "approval":
        data[env]["can_admins_bypass"] = True
    if fault == "wrong-id":
        data[env]["id"] = 123
    if fault == "policy":
        doc["channels"][APP]["route"] = "hold"
    if fault == "duplicate":
        data[path] = page("variables", [{"name": "same"}] * 2)
    if fault:
        with pytest.raises(Hold):
            inspect(doc, data)
        return
    result = inspect(doc, data)
    assert result["pin_matches"] and result["scope"] == "owner-inspection-only"
    assert result["main"] == FLEET and result["configuration_findings"] == []


def test_unconfigured_report_and_no_unrelated_data():
    doc = {
        "schema": 1,
        "archive": None,
        "controller": None,
        "attestor": None,
        "channels": {app: {"route": "legacy"} for app in setup.APPS},
    }
    data = fixture(doc)
    data["/actions/variables?per_page=100"] = page(
        "variables", [{"name": "other", "value": "sensitive"}]
    )
    data["/actions/secrets?per_page=100"] = page(
        "secrets", [{"name": "OTHER_PRIVATE_NAME"}, {"name": "DOCKERHUB_PUBLISH_TOKEN"}]
    )
    data["/environments?per_page=100"] = page(
        "environments", [{"name": "registry-publish", "id": setup.gate.REGISTRY}]
    )
    data["/environments/registry-publish/secrets?per_page=100"] = page("secrets", [])
    result = inspect(doc, data)
    assert not result["pin_matches"]
    assert {
        "missing-environment/archive-ingest",
        "legacy-docker-credentials-still-present",
        "archive-unconfigured",
        "missing-protected-configuration/registry-publish",
    } <= set(result["configuration_findings"])
    assert "sensitive" not in str(result) and "OTHER_PRIVATE_NAME" not in str(result)


def test_get_only_fixed_repo(monkeypatch):
    observed = []

    def run(args, **kwargs):
        observed.append(args)
        assert args[:6] == ["gh", "api", "--hostname", "github.com", "--method", "GET"]
        return SimpleNamespace(returncode=0, stdout=b"{}")

    monkeypatch.setattr(setup.subprocess, "run", run)
    for url in (
        "https://example.com/",
        setup.ROOT + "-other",
        setup.ROOT + "/../other",
        setup.ROOT + "/x?arbitrary=1",
    ):
        with pytest.raises(Hold):
            setup.get(url)
    assert setup.get(setup.ROOT + "/actions/variables?per_page=100") == {}
    assert len(observed) == 1 and "--jq" in observed[0]
