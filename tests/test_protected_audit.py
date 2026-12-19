"""Protected releases are audited independently of pending source changes."""

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_channel_audit as history
import test_production_publish as publishing
from test_release_listing import Releases
import test_release_smoke as shipped
import yaml

from aio_fleet import alerts, cli, fleet_dashboard, fleet_queue, release_plan
from aio_fleet import release_transaction, upstream
from aio_fleet import protected_audit as public
from aio_fleet import workflow_jobs as jobs
from aio_fleet.journal import transaction
from aio_fleet.manifest import load_manifest
from aio_fleet.promotion import Hold
from aio_fleet.qualified_transfer import digest

ROOT = Path("fleet.yml").resolve()
APP = "honcho-aio"
MAIN, RELEASE, LEDGER = (x * 40 for x in "abc")
REPO = load_manifest(ROOT).repo(APP)


def never(*args, **kwargs):
    pytest.fail("unexpected legacy operation")


def test_mixed_monitor_only_requests_legacy_writes(monkeypatch, tmp_path):
    names = ["honcho-aio", "fastcrw-aio", "gbrain-aio", "example-aio"]
    manifest = tmp_path / "fleet.yml"
    repos = {n: {"path": str(tmp_path)} for n in names}
    manifest.write_text(yaml.safe_dump({"owner": "wgross19", "repos": repos}))
    output = tmp_path / "monitor.json"
    for key in jobs._secret_environment_keys():
        monkeypatch.delenv(key)
    seen = {}

    def child(args, *, env, **kwargs):
        name = args[args.index("--repo") + 1]
        assert not any(jobs._secret_environment_key(key) for key in env)
        seen[name] = "--write" in args
        row = {"repo": name, "results": []}
        if name == APP:
            row = {"repo": name, "error": "upstream unavailable"}
        elif name == "fastcrw-aio":
            row["actions"] = [{"action": "upserted-pr"}]
        return subprocess.CompletedProcess(args, 0, json.dumps({"repos": [row]}), "")

    monkeypatch.setattr(jobs.subprocess, "run", child)
    doc = jobs.upstream_monitor_checkouts(
        manifest_path=manifest, output_path=output, mutate=True, dry_run=False
    )
    assert seen == {n: n == "example-aio" for n in names}
    assert doc == json.loads(output.read_bytes()) and doc["status"] == 1
    errors = {r["repo"]: r["error"] for r in doc["repos"] if "error" in r}
    assert errors == {
        APP: "upstream unavailable",
        "fastcrw-aio": "invalid monitor response",
    }


@pytest.mark.parametrize(
    "case",
    [
        "clean",
        "blocked",
        "forged",
        "dirty",
        "new-file",
        "missing",
        "stale",
        "wrong-source",
        "stale-commit",
        "missing-commit",
        "false-flag",
        "moved",
        "wrong-path",
        "changed-after-validation",
    ],
)
def test_protected_handoff(case, monkeypatch, tmp_path):
    checkout = tmp_path / APP
    checkout.mkdir()
    dockerfile = checkout / "Dockerfile"
    dockerfile.write_text(f"ARG HONCHO_VERSION=v1.0.0\nARG HONCHO_GIT_SHA={MAIN}\n")

    def git(*args):
        subprocess.run(["git", *args], cwd=checkout, check=True, capture_output=True)

    git("init")
    git("add", "Dockerfile")
    git(
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-m",
        "base",
    )
    # A single-branch clone can omit the optional symbolic origin/HEAD.
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    if case == "moved":
        git(
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "--allow-empty",
            "-m",
            "other",
        )
    result = {
        "repo": APP,
        "component": "honcho",
        "source": "github-tags",
        "strategy": "pr",
        "dockerfile": str(dockerfile),
        "current_version": "v1.0.0",
        "latest_version": "v1.1.0",
        "version_update": True,
        "commit_update": True,
        "current_commit": MAIN,
        "latest_commit": RELEASE,
    }
    if case == "stale-commit":
        result["current_commit"] = LEDGER
    if case == "missing-commit":
        result.pop("current_commit")
    if case == "false-flag":
        result["version_update"] = False
    row = {"repo": APP, "results": [result]}
    if case == "blocked":
        result["blocked_reason"] = "not eligible"
    if case == "dirty":
        dockerfile.write_text("ARG HONCHO_VERSION=v1.1.0\n")
        git("add", "Dockerfile")
    if case == "new-file":
        (checkout / "hidden").touch()
    if case == "forged":
        row["actions"] = [{"action": "upserted-pr"}]
    if case == "missing":
        row["results"] = []
    if case == "stale":
        result["current_version"] = "v0.1.0"
    if case == "wrong-source":
        result["source"] = "github-releases"
    if case == "wrong-path":
        result["dockerfile"] = str(tmp_path / "Dockerfile")
    src = tmp_path / "initial.json"
    ok = tmp_path / "validated.json"
    src.write_text(json.dumps({"repos": [row]}))
    monkeypatch.setattr(jobs, "create_or_update_upstream_pr", never)
    manifest = yaml.safe_load(ROOT.read_bytes())
    manifest["repos"] = {APP: manifest["repos"][APP]}
    path = tmp_path / "fleet.yml"
    path.write_text(yaml.safe_dump(manifest))
    args = {"manifest_path": path, "checkout_root": tmp_path}
    validated = jobs.validate_upstream_monitor_report(
        **args, report_path=src, output_path=ok
    )
    if case not in {"clean", "blocked", "changed-after-validation"}:
        assert validated["status"] == 1
        assert validated["repos"][0]["error"]
        return
    assert validated["status"] == 0 and validated["repos"][0]["actions"] == []
    if case == "changed-after-validation":
        (checkout / "hidden").touch()
    doc = jobs.apply_upstream_monitor_actions(
        **args, report_path=ok, output_path=tmp_path / "final.json"
    )
    if case == "changed-after-validation":
        assert doc["status"] == 1
        return
    assert doc["status"] == 0
    reason = (
        "blocked-upstream-update" if case == "blocked" else "protected-release-channel"
    )
    assert doc["repos"][0]["actions"][0]["reason"] == reason
    assert (
        dockerfile.read_text()
        == f"ARG HONCHO_VERSION=v1.0.0\nARG HONCHO_GIT_SHA={MAIN}\n"
    )
    assert doc["repos"][0]["results"][0]["latest_commit"] == RELEASE


def baseline(monkeypatch):
    versions = history.versions
    index = {k: digest(history.read("image:" + k)) for k in [*versions, "latest"]}
    initial = {
        "app": APP,
        "floor": versions[0],
        "history": history.expected(REPO, versions, history.rows),
        "versions": versions,
        "indexes": index,
        "previous": dict.fromkeys(["ghcr", "dockerhub"], index["latest"]),
    }
    data = {
        "initial": initial,
        "floor": versions[0],
        "schema": 1,
        "repo": REPO.github_repo,
        "active": None,
    }
    activation = transaction(initial)
    policy = {"channels": {APP: {"route": "sealed", "activation": activation}}}
    monkeypatch.setattr(public, "_policy_text", lambda: json.dumps(policy))
    monkeypatch.setattr(public.chain, "tree", lambda *a: (LEDGER, {"release.json": 1}))
    monkeypatch.setattr(public.chain, "file_at", lambda *a: json.dumps(data))
    monkeypatch.setattr(public.origin, "prior_releases", lambda r: versions)
    ledger = [LEDGER]

    def get(url):
        ref = url.split("/git/ref/")[1]
        assert ref in ("heads/factory-release-" + APP, "tags/" + versions[0])
        sha = ledger[-1] if ref.startswith("heads/") else RELEASE
        return {"ref": "refs/" + ref, "object": {"type": "commit", "sha": sha}}

    monkeypatch.setattr(public, "http_json", get)
    changed = {}

    def read(ref):
        tag = ref.split(":")[-1]
        if tag in ("sha-" + RELEASE, "v3.3.0"):
            tag = versions[0]
        return changed.get(ref, history.read("image:" + tag))

    monkeypatch.setattr(
        public.origin, "Anonymous", lambda app: SimpleNamespace(read=read)
    )
    return data, ledger, changed


def test_sealed_reads_frozen_tags_no_checkout(monkeypatch, tmp_path, capsys):
    baseline(monkeypatch)
    monkeypatch.setattr(jobs, "_checkout_refs", never)
    monkeypatch.setattr(
        jobs, "load_manifest", lambda p: SimpleNamespace(repos={APP: REPO})
    )
    monkeypatch.setattr(jobs, "publish_components_required", never)
    out = tmp_path / "audit.json"
    report = jobs.registry_audit_checkouts(
        manifest_path=ROOT,
        checkout_root=tmp_path,
        output_path=out,
        token="",
        github_output=None,
    )
    assert report == json.loads(out.read_bytes())
    assert not capsys.readouterr().out and report["status"] == 0
    row = report["repos"][0]
    assert row["sha"] == RELEASE and row["version"] == history.versions[0]
    assert len(row["dockerhub"]) == len(row["ghcr"]) == 5
    assert "dub19/honcho-aio:sha-" + RELEASE in row["dockerhub"]


@pytest.mark.parametrize(
    "case",
    ["writer", "active", "alias", "source", "arm", "activation", "race", "redact"],
)
def test_sealed_fails_closed(case, monkeypatch):
    data, ledger, changed = baseline(monkeypatch)
    if case == "writer":
        data["writer"] = {}
    if case == "active":
        data["active"] = {}
    if case == "activation":
        data["initial"]["floor"] = "changed"
    if case == "alias":
        changed["ghcr.io/wgross19/honcho-aio:v3.3.0"] = b"different"
    if case == "source":
        changed["docker.io/dub19/honcho-aio:sha-" + RELEASE] = None
    if case == "arm":
        changed["ghcr.io/wgross19/honcho-aio:latest"] = b"{}"
    if case == "race":
        aliases = public._aliases

        def swap(*args):
            result = aliases(*args)
            ledger.append(MAIN)
            return result

        monkeypatch.setattr(public, "_aliases", swap)
    if case == "redact":

        def fail(*args):
            raise OSError("sensitive URL")

        monkeypatch.setattr(public, "http_json", fail)
    row = public.audit(REPO)
    assert row["failures"] and not row["sha"]
    assert "sensitive URL" not in str(row)
    if case == "race":
        assert "Release ledger changed during audit" in row["failures"][0]


@pytest.mark.parametrize("name", ["fastcrw-aio", "gbrain-aio"])
def test_held_manual_latest_and_formal_version(name, monkeypatch):
    policy = {"channels": {name: {"route": "hold"}}}
    monkeypatch.setattr(public, "_policy_text", lambda: json.dumps(policy))
    repo = load_manifest(ROOT).repo(name)
    manual = json.loads(Path("docs/legacy-channels.json").read_bytes())[name]
    version = manual["newest_release"]
    indexes = {
        version: digest(b"old"),
        manual["source_tag"]: manual["index"],
        "latest": manual["index"],
    }
    report = {"manifests": {"docker.io/" + repo.image_name: indexes}}
    monkeypatch.setattr(
        public.origin, "observe_history", lambda r: (MAIN, manual, [version], report)
    )
    monkeypatch.setattr(public.chain, "tip", lambda r: MAIN)
    monkeypatch.setattr(public.origin, "prior_releases", lambda r: [version])
    monkeypatch.setattr(public, "_ref", lambda *a: RELEASE)
    monkeypatch.setattr(
        public.origin, "Anonymous", lambda n: SimpleNamespace(read=lambda r: b"old")
    )
    row = public.audit(repo)
    assert not row["failures"] and row["sha"] == manual["source_tag"][4:]
    assert row["index"] == manual["index"]
    assert (
        row["version"] == ""
        and row["release"] == version
        and row["delivery"] == "manual"
    )
    assert any(r.endswith("sha-" + RELEASE) for r in row["dockerhub"])
    assert any(r.endswith(manual["source_tag"]) for r in row["ghcr"])
    monkeypatch.setattr(public.origin, "prior_releases", lambda r: [version, "other"])
    assert public.audit(repo)["failures"]


def test_bound_source_is_not_publication(tmp_path, monkeypatch):
    f = publishing.fixture(tmp_path, monkeypatch)
    data = f.ledger.data
    monkeypatch.setattr(public, "_ledger", lambda *args: data)
    seen = []
    monkeypatch.setattr(public.origin, "validate", lambda r, c: seen.append(c))
    monkeypatch.setattr(public, "_aliases", lambda r, v, i: v)
    assert public._snapshot(f.repo, f.config, LEDGER) == data["floor"]
    assert seen == [data["initial"]]
    data["active"]["verified"] = ["dockerhub/latest"]
    with pytest.raises(Hold):
        public._snapshot(f.repo, f.config, LEDGER)


def test_complete_delivery_requires_both_readbacks(tmp_path, monkeypatch):
    f = shipped.distributed(tmp_path, monkeypatch)
    monkeypatch.setattr(public, "_ledger", lambda *args: f.ledger.data)
    calls = []
    monkeypatch.setattr(public.readback, "observe", lambda r, i, reg: calls.append(reg))
    monkeypatch.setattr(public.origin, "prior_releases", lambda r: f.source["versions"])
    result = public._snapshot(f.repo, f.config, LEDGER)
    assert result["sha"] == f.item["source"] and calls == ["dockerhub", "ghcr"]
    assert result["version"] == f.item["version"]
    assert result["release"] == f.source["floor"]
    assert result["delivery"] == "awaiting-release"
    f.ledger.data["active"]["records"]["rollback"] = {}
    with pytest.raises(Hold):
        public._snapshot(f.repo, f.config, LEDGER)


def test_protected_plan_never_suggests_a_legacy_writer(monkeypatch):
    baseline(monkeypatch)
    monkeypatch.setattr(release_plan, "_git_head", lambda path: MAIN)
    monkeypatch.setattr(release_plan, "compute_registry_tags", never)
    monkeypatch.setattr(fleet_dashboard, "compute_registry_tags", never)
    row = fleet_dashboard._repo_registry_states(REPO)["aio"]
    monkeypatch.setattr(release_plan, "audit_channel", never)
    plan = release_plan.release_plan_for_manifest(
        SimpleNamespace(repos={APP: REPO}),
        include_registry=True,
        channel_audits={APP: row},
    )[0]
    assert plan["sha"] == MAIN and plan["registry_sha"] == RELEASE
    assert not plan["operator_commands"] and plan["registry_state"] == "ok"
    stale = dict(plan, state="publish-missing", registry_failures=["missing"])
    assert not fleet_queue._release_actions([stale])
    assert not fleet_queue._upstream_actions([{"repo": APP, "update": True}])
    assert not cli._release_reconcile_actions([stale])
    lines = []
    fleet_dashboard._render_next_commands(
        lines, [{"repo": APP, "registry_detail": {"failures": ["missing"]}}], [], []
    )
    assert "registry publish" not in str(lines)
    assert "registry verify" in str(lines)


def test_closed_reservation_cannot_be_rebound(tmp_path, monkeypatch):
    f = shipped.distributed(tmp_path, monkeypatch)
    data = f.ledger.data
    record = data["active"]
    records = record["records"]
    wanted = public.listing.expected(f.repo, f.entry, f.state)
    github = Releases(f.repo, wanted)
    records["github_release"] = public.listing.release(
        f.repo, wanted, call=github, create=True
    )
    records["smoke"] = {
        "subject": transaction(f.item),
        "run": {"path": public.listing.SMOKE, "attempt": 1},
        "receipts": {"dockerhub-amd64": {}, "ghcr-amd64": {}},
    }
    records["listing"] = {"catalog": {"merged": True}, "feed": {"updated": 1}}
    data.update(active=None, last=record, floor=f.state["version"])
    monkeypatch.setattr(public, "_ledger", lambda *a: data)
    monkeypatch.setattr(public, "_github", github)
    monkeypatch.setattr(public.origin, "validate", lambda *a: None)
    monkeypatch.setattr(
        public,
        "_aliases",
        lambda *a: {
            "sha": github.ref["object"]["sha"],
            "version": f.item["version"],
            "index": f.item["index"],
        },
    )
    check = lambda: public._snapshot(f.repo, f.config, LEDGER)
    assert check()["sha"] == f.item["source"]
    github.ref["object"]["sha"] = "9" * 40
    with pytest.raises(Hold):
        check()
    github.ref["object"]["sha"] = f.item["source"]
    records["restored"] = {}
    with pytest.raises(Hold):
        check()
    assert github.writes == 1


@pytest.mark.parametrize(
    "payload",
    [None, "{", "{}", "[]", '{"repos":[]}', '{"repos":null}', '{"repos":[{},{}]}'],
)
def test_invalid_handoff_cannot_succeed(payload, tmp_path, monkeypatch):
    path = tmp_path / "handoff"
    if payload is not None:
        path.write_text(payload)
    monkeypatch.setattr(jobs, "create_or_update_upstream_pr", never)
    for op in [
        jobs.validate_upstream_monitor_report,
        jobs.apply_upstream_monitor_actions,
    ]:
        doc = op(
            manifest_path=ROOT,
            checkout_root=tmp_path,
            report_path=path,
            output_path=tmp_path / "out",
        )
        assert doc["status"] == 1
        assert alerts.summarize_report("upstream-monitor", doc)[0] == "failure"


def test_only_direct_matching_legacy_actions_are_queued(tmp_path, monkeypatch):
    path = tmp_path / "actions"
    legacy = "example-aio"
    monkeypatch.setattr(
        jobs,
        "load_manifest",
        lambda _: SimpleNamespace(
            repos={APP: REPO, legacy: SimpleNamespace(name=legacy, raw={})}
        ),
    )
    action = {"action": "upserted-pr", "sha": MAIN, "repo": legacy, "branch": "bot"}
    rows = [
        {"repo": APP, "actions": [dict(action, repo=APP)]},
        {"repo": APP, "actions": [action]},
        {"repo": legacy, "results": [{"skipped_versions": [action]}]},
        {"repo": legacy, "error": "failure", "actions": [action]},
        {"repo": legacy, "actions": [dict(action, sha=RELEASE)]},
    ]
    path.write_text(json.dumps({"repos": rows}))
    doc = jobs.upstream_poll_targets(
        report_path=path, manifest_path=ROOT, github_output=None
    )
    assert [(r["repo"], r["sha"], r["publish"]) for r in doc["targets"]] == [
        (legacy, RELEASE, False)
    ]


@pytest.mark.parametrize("name", ["gbrain-aio", "fastcrw-aio"])
def test_secondary_and_archive_pins(tmp_path, monkeypatch, name):
    repo = jobs._repo_with_path(load_manifest(ROOT).repo(name), tmp_path)
    monkeypatch.setattr(jobs, "_changed_paths", lambda _: set())
    monkeypatch.setattr(
        jobs.subprocess, "check_output", lambda *a, **k: MAIN + "\n" + MAIN + "\n"
    )
    pins = {}
    results = []
    for cfg in upstream.monitor_configs(repo):
        result = {
            "component": cfg["component"],
            "strategy": cfg["strategy"],
            "source": cfg["source"],
        }
        for field in ("version", "digest", "commit", "tarball_sha"):
            key = cfg.get(field + "_key")
            if key:
                value = "v1.0.0" if field == "version" else "a" * 64
                pins[key] = value
                result["current_" + field] = result["latest_" + field] = value
                result[field + "_update"] = False
        results.append(result)
    (tmp_path / "Dockerfile").write_text(
        "".join(f"ARG {k}={v}\n" for k, v in pins.items())
    )
    row = {"repo": name, "results": results}
    jobs._validate_upstream_report_item(repo, row)
    assert not jobs._append_upstream_monitor_actions(repo, [row])[0]["actions"]
    field = "tarball_sha" if name == "fastcrw-aio" else "commit"
    results[0]["current_" + field] = results[0]["latest_" + field] = "b" * 64
    with pytest.raises(ValueError):
        jobs._validate_upstream_report_item(repo, row)


def test_combined_failure_is_hard_even_with_manual_alias(monkeypatch):
    def outage(repo):
        raise Hold("missing :latest and :sha-" + RELEASE)

    monkeypatch.setattr(public, "_published", outage)
    row = fleet_dashboard._repo_registry_states(REPO)["aio"]
    assert row["state"] == "failed"
    monkeypatch.setattr(release_plan, "_git_head", lambda path: MAIN)
    plan = release_plan.release_plan_for_repo(REPO, include_registry=True)
    assert not plan["registry_verified"] and plan["registry_state"] == "failed"
    assert plan["state"] == "blocked"
    details = [
        {"repo": APP, "component": "honcho", "strategy": "pr"},
        {"repo": APP, "component": "bun", "strategy": "notify"},
    ]
    fleet_dashboard._apply_release_states(details, [plan], [row])
    assert details[0]["registry"].startswith("failed")
    assert not details[1].get("registry_detail")
    actions = release_transaction._operator_commands(REPO, components=["aio"], sha=MAIN)
    assert actions["registry_verify"] and not actions["control_check_publish"]
    assert "--sha" not in str(actions)
    assert (
        cli.main(["release", "plan", "--repo", APP, "--registry", "--format", "json"])
        == 1
    )


def test_summary_uses_only_validated_reports():
    steps = yaml.safe_load(Path(".github/workflows/control-plane.yml").read_bytes())[
        "jobs"
    ]["control-plane"]["steps"]
    summary = next(
        step["run"] for step in steps if step["name"] == "Publish upstream summary"
    )
    assert "validate-monitor.outcome" in summary and "apply-monitor.outcome" in summary
    assert (
        "validated-report.json" in summary
        and "upstream-monitor/report.json" not in summary
    )
