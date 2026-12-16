import base64
import json
import sys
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
    for status in setup.OPEN:
        data[setup.QUEUE + f"?status={status}&per_page=100"] = page("workflow_runs", [])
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
        for name, rule in setup.gate.rule_plans(controller["app"]).items():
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
    for app in (0, True, "201", setup.gate.ISSUER, 15368):
        with pytest.raises(Hold):
            setup.gate.rule_plans(app)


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
        ledger["bypass_actors"][0]["actor_id"] = setup.gate.ISSUER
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
    assert (
        setup.ARCHIVE not in result["environments"]["registry-publish"]["missing_names"]
    )
    assert {
        "missing-environment/archive-ingest",
        "legacy-docker-credentials-still-present",
        "archive-unconfigured",
        "missing-protected-configuration/registry-publish",
    } <= set(result["configuration_findings"])
    assert "sensitive" not in str(result) and "OTHER_PRIVATE_NAME" not in str(result)


LEGACY_NAMES = (
    "DOCKERHUB_PUBLISH_TOKEN",
    "DOCKERHUB_DELETE_TOKEN",
    "DOCKERHUB_TOKEN",
    "DOCKERHUB_USERNAME",
)
LOCATIONS = (
    "actions",
    "environments/registry-publish",
    "environments/release-control",
    "environments/archive-ingest",
    "environments/archive-recovery",
    "environments/unrelated",
)


def add_unrelated(data):
    rows = data["/environments?per_page=100"]["environments"]
    data["/environments?per_page=100"] = page(
        "environments", [*rows, {"name": "unrelated", "id": 99}]
    )
    for kind in ("secrets", "variables"):
        data[f"/environments/unrelated/{kind}?per_page=100"] = page(kind, [])


def add_setting(data, scope, kind, name):
    path = f"/{scope}/{kind}?per_page=100"
    record = {"name": name}
    if kind == "variables":
        record["value"] = "fixture-private"
    data[path] = page(kind, [*data[path][kind], record])


@pytest.mark.parametrize("scope", LOCATIONS)
@pytest.mark.parametrize("name", LEGACY_NAMES)
def test_find_legacy_publisher_in_every_scope(scope, name):
    doc = config()
    data = fixture(doc)
    add_unrelated(data)
    add_setting(data, scope, "secrets", name)
    result = inspect(doc, data)
    assert result["configuration_findings"] == [
        "legacy-docker-credentials-still-present"
    ]
    assert f'"{name}"' not in json.dumps(result)


def test_case_aliases_cannot_hide_a_legacy_token():
    doc = config()
    data = fixture(doc)
    add_setting(
        data, "environments/registry-publish", "secrets", "dockerhub_publish_token"
    )
    assert inspect(doc, data)["configuration_findings"] == [
        "legacy-docker-credentials-still-present"
    ]


def test_legacy_copies_count_once_without_listing_unrelated_names():
    doc = config()
    data = fixture(doc)
    add_unrelated(data)
    for scope in LOCATIONS:
        add_setting(data, scope, "secrets", "DOCKERHUB_PUBLISH_TOKEN")
    add_setting(data, "environments/unrelated", "secrets", "SOMETHING_ELSE")
    add_setting(data, "environments/unrelated", "variables", "UNRELATED_VARIABLE")
    result = inspect(doc, data)
    assert result["configuration_findings"] == [
        "legacy-docker-credentials-still-present"
    ]
    assert all(
        v not in str(result)
        for v in (
            "SOMETHING_ELSE",
            "UNRELATED_VARIABLE",
            "fixture-private",
            "unrelated",
        )
    )


@pytest.mark.parametrize("scope", LOCATIONS)
@pytest.mark.parametrize(
    "name", [*LEGACY_NAMES, *sorted(setup.ISOLATED), "AIO_FLEET_APP_PRIVATE_KEY"]
)
def test_credential_variable_outside_reviewed_scope(scope, name):
    doc = config()
    data = fixture(doc)
    add_unrelated(data)
    add_setting(data, scope, "variables", name.lower())
    with pytest.raises(Hold) as exc:
        inspect(doc, data)
    assert "fixture-private" not in str(exc.value) and name.lower() not in str(
        exc.value
    )


def test_environment_outside_placement_cannot_override_active_policy():
    doc = config()
    data = fixture(doc)
    add_unrelated(data)
    add_setting(data, "environments/unrelated", "variables", "fleet_active_policy")
    with pytest.raises(Hold):
        inspect(doc, data)


@pytest.mark.parametrize("kind", ["secrets", "variables", "environments"])
def test_duplicate_case_aliases_fail_closed(kind):
    response = page(kind, [{"name": "alias"}, {"name": "ALIAS"}])
    with pytest.raises(Hold):
        setup.page(lambda _: response, "/test", kind)


@pytest.mark.parametrize("count,name", [(True, "ok"), (1, ""), (1, None), (1, 12)])
def test_malformed_scope_page_is_incomplete(count, name):
    response = {"total_count": count, "secrets": [{"name": name}]}
    with pytest.raises(Hold):
        setup.page(lambda _: response, "/test", "secrets")


@pytest.mark.parametrize(
    "response",
    [
        None,
        [],
        {},
        {"secrets": [None], "total_count": 1},
        {"secrets": {}, "total_count": 0},
    ],
)
def test_missing_or_invalid_page_structure_is_incomplete(response):
    with pytest.raises(Hold):
        setup.page(lambda _: response, "/test", "secrets")


def test_environment_variable_filter_never_returns_values(monkeypatch):
    def run(args, **kwargs):
        assert args[:6] == ["gh", "api", "--hostname", "github.com", "--method", "GET"]
        assert args[-2] == "--jq"
        assert ".value" not in args[-1]
        return SimpleNamespace(returncode=0, stdout=b"{}")

    monkeypatch.setattr(setup.subprocess, "run", run)
    setup.get(setup.ROOT + "/environments/unrelated/variables?per_page=100")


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


@pytest.mark.parametrize("scope", LOCATIONS[1:])
def test_editor_cannot_be_shadowed_by_environment_secrets(scope):
    doc = config()
    data = fixture(doc)
    add_unrelated(data)
    add_setting(data, scope, "secrets", "aio_fleet_app_private_key")
    with pytest.raises(Hold, match="editor"):
        inspect(doc, data)


def test_owner_inspection_shows_queue_and_inactive_pin():
    doc = config()
    data = fixture(doc)
    data["/actions/variables?per_page=100"] = page("variables", [])
    data[setup.QUEUE + "?status=waiting&per_page=100"] = page(
        "workflow_runs",
        [
            {
                "path": ".github/workflows/control-plane.yml",
                "head_sha": "a" * 40,
                "id": 15,
            }
        ],
    )
    jobs = data["/actions/runs/15/jobs?per_page=100"] = page(
        "jobs",
        [
            {
                "name": "manual-registry-publish (" + APP + " / aio / sensitive)",
                "status": "waiting",
            }
        ],
    )
    result = inspect(doc, data)
    assert result["configuration_findings"] == [
        "sealed-policy-not-activated",
        "legacy-publisher-pending/" + APP,
    ]
    assert result["pending_legacy_publishers"][APP] == 1
    assert result["registry_write_access"] == "untested"
    assert "sensitive" not in str(result)
    jobs["total_count"] = 42
    held = inspect(doc, data)
    assert held["pending_legacy_publishers"] is None
    assert "legacy-publisher-drain-unverified" in held["configuration_findings"]


def test_only_approved_status_queries(monkeypatch):
    requests = []

    def run(args, **kwargs):
        requests.append(args)
        return SimpleNamespace(returncode=0, stdout=b"{}")

    monkeypatch.setattr(setup.subprocess, "run", run)
    path = setup.ROOT + setup.QUEUE
    setup.get(path + "?status=waiting&per_page=100")
    for query in (
        "?status=completed&per_page=100",
        "?status=waiting&per_page=50",
        "?status=waiting&per_page=100&event=push",
    ):
        with pytest.raises(Hold):
            setup.get(path + query)
    assert len(requests) == 1 and "GET" in requests[0]


@pytest.mark.parametrize("key", ["ledger_rule", "history_rule"])
def test_hidden_bypass_must_be_checked_by_admin_only(key):
    doc = config()
    data = fixture(doc)
    rid = doc["controller"][key]
    del data[f"/rulesets/{rid}"]["bypass_actors"]
    setup.gate.ledger_details(
        doc["controller"], lambda url: data[url.removeprefix(setup.ROOT)], owner=False
    )
    with pytest.raises(Hold, match="bypass"):
        inspect(doc, data)


@pytest.mark.parametrize("job", ["control-plane", "poll-check (fastcrw-aio / main)"])
def test_old_completed_checks_cannot_substitute_for_publisher_matrix(job):
    def read(url):
        if url.endswith("/jobs?per_page=100"):
            return page("jobs", [{"name": job, "status": "completed"}])
        rows = (
            [
                {
                    "path": ".github/workflows/control-plane.yml",
                    "id": 10,
                    "head_sha": "f" * 40,
                }
            ]
            if "status=in_progress" in url
            else []
        )
        return page("workflow_runs", rows)

    with pytest.raises(Hold, match="matrix expansion"):
        setup.legacy_queue(read, FLEET)


@pytest.mark.parametrize(
    "issue",
    [
        "legacy-docker-credentials-still-present",
        "missing-protected-configuration/registry-publish",
        "missing-environment/archive-ingest",
        "editor-identity-unconfigured",
        "legacy-publisher-drain-unverified",
        "legacy-publisher-pending/honcho-aio",
    ],
)
def test_owner_inspect_fails_after_printing_sealed_credential_findings(
    monkeypatch, capsys, issue
):
    report = {"routes": {APP: "sealed"}, "configuration_findings": [issue]}
    monkeypatch.setattr(sys, "argv", ["release_setup", "inspect"])
    monkeypatch.setattr(setup, "policy", lambda: config())
    monkeypatch.setattr(setup, "inspect", lambda _: report)
    with pytest.raises(SystemExit, match="credential"):
        setup.main()
    assert json.loads(capsys.readouterr().out) == report
    report["routes"][APP] = "legacy"
    setup.main()
    assert json.loads(capsys.readouterr().out) == report
