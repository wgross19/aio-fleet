from __future__ import annotations

import io
import json
import subprocess
import urllib.error
from dataclasses import replace
from pathlib import Path

import pytest

from aio_fleet import safety
from aio_fleet.manifest import load_manifest
from aio_fleet.upstream import UpstreamMonitorResult


def test_pin_only_update_is_ok(tmp_path: Path, monkeypatch) -> None:
    repo = load_manifest(_manifest(tmp_path)).repo("example-aio")
    _write_xml(tmp_path / "example-aio.xml", targets=["8080"])
    monkeypatch.setattr(safety, "release_notes_text", lambda _result: "Bug fixes")

    assessment = safety.assess_upstream_pr(
        repo,
        result=_result(tmp_path),
        pr=_pr(
            files=["Dockerfile"], checks=[_check("aio-fleet / required", "SUCCESS")]
        ),
        signed_state="verified",
        check_state="success",
    )

    assert assessment.safety_level == "ok"  # nosec B101
    assert assessment.config_delta == "none"  # nosec B101
    assert assessment.template_impact == "manifest-targets-present"  # nosec B101


def test_runtime_smoke_missing_check_warns(tmp_path: Path, monkeypatch) -> None:
    repo = load_manifest(
        _manifest(tmp_path, integration_args="tests/integration")
    ).repo("example-aio")
    _write_xml(tmp_path / "example-aio.xml", targets=["8080"])
    monkeypatch.setattr(safety, "release_notes_text", lambda _result: "Bug fixes")

    assessment = safety.assess_upstream_pr(
        repo,
        result=_result(tmp_path),
        pr=_pr(
            files=["Dockerfile"], checks=[_check("aio-fleet / required", "SUCCESS")]
        ),
        signed_state="verified",
        check_state="success",
    )

    assert assessment.safety_level == "warn"  # nosec B101
    assert assessment.runtime_smoke == "configured-not-seen"  # nosec B101
    assert any(
        "no PR runtime check" in item for item in assessment.warnings
    )  # nosec B101


def test_runtime_smoke_failure_blocks(tmp_path: Path, monkeypatch) -> None:
    repo = load_manifest(
        _manifest(tmp_path, integration_args="tests/integration")
    ).repo("example-aio")
    _write_xml(tmp_path / "example-aio.xml", targets=["8080"])
    monkeypatch.setattr(safety, "release_notes_text", lambda _result: "Bug fixes")

    assessment = safety.assess_upstream_pr(
        repo,
        result=_result(tmp_path),
        pr=_pr(
            files=["Dockerfile"],
            checks=[
                _check("aio-fleet / required", "SUCCESS"),
                _check("integration-tests", "FAILURE"),
            ],
        ),
        signed_state="verified",
        check_state="success",
    )

    assert assessment.safety_level == "blocked"  # nosec B101
    assert assessment.runtime_smoke == "failed"  # nosec B101
    assert any(  # nosec B101
        "runtime/integration check failed" in item for item in assessment.failures
    )


def test_safety_gh_reads_use_dashboard_token(monkeypatch) -> None:
    captured_env: dict[str, str] = {}

    def fake_run(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        nonlocal captured_env
        captured_env = dict(kwargs.get("env") or {})
        return subprocess.CompletedProcess(
            args=args,
            returncode=0,
            stdout="[]",
            stderr="",
        )

    monkeypatch.setenv("AIO_FLEET_DASHBOARD_TOKEN", "dashboard-token")
    monkeypatch.setenv("AIO_FLEET_UPSTREAM_TOKEN", "upstream-token")
    monkeypatch.setenv("AIO_FLEET_CHECK_TOKEN", "check-token")
    monkeypatch.setenv("GH_TOKEN", "lower-priority-token")
    monkeypatch.setenv("GITHUB_TOKEN", "repo-token")
    monkeypatch.setattr(safety.subprocess, "run", fake_run)

    assert safety._gh_json(["api", "repos/wgross19/private"]) == []  # nosec B101
    assert captured_env["GH_TOKEN"] == "dashboard-token"  # nosec B101
    assert "AIO_FLEET_DASHBOARD_TOKEN" not in captured_env  # nosec B101
    assert "AIO_FLEET_CHECK_TOKEN" not in captured_env  # nosec B101
    assert "GITHUB_TOKEN" not in captured_env  # nosec B101


def test_missing_required_check_blocks(tmp_path: Path, monkeypatch) -> None:
    repo = load_manifest(_manifest(tmp_path)).repo("example-aio")
    _write_xml(tmp_path / "example-aio.xml", targets=["8080"])
    monkeypatch.setattr(safety, "release_notes_text", lambda _result: "Bug fixes")

    assessment = safety.assess_upstream_pr(
        repo,
        result=_result(tmp_path),
        pr=_pr(files=["Dockerfile"], checks=[]),
        signed_state="verified",
    )

    assert assessment.safety_level == "blocked"  # nosec B101
    assert any(  # nosec B101
        "aio-fleet / required check is missing" in item for item in assessment.failures
    )


def test_pending_required_check_blocks(tmp_path: Path, monkeypatch) -> None:
    repo = load_manifest(_manifest(tmp_path)).repo("example-aio")
    _write_xml(tmp_path / "example-aio.xml", targets=["8080"])
    monkeypatch.setattr(safety, "release_notes_text", lambda _result: "Bug fixes")

    assessment = safety.assess_upstream_pr(
        repo,
        result=_result(tmp_path),
        pr=_pr(
            files=["Dockerfile"],
            checks=[{"name": "aio-fleet / required", "status": "IN_PROGRESS"}],
        ),
        signed_state="verified",
    )

    assert assessment.safety_level == "blocked"  # nosec B101
    assert any(  # nosec B101
        "aio-fleet / required check is in_progress" in item
        for item in assessment.failures
    )


def test_missing_signed_state_blocks(tmp_path: Path, monkeypatch) -> None:
    repo = load_manifest(_manifest(tmp_path)).repo("example-aio")
    _write_xml(tmp_path / "example-aio.xml", targets=["8080"])
    monkeypatch.setattr(safety, "release_notes_text", lambda _result: "Bug fixes")

    assessment = safety.assess_upstream_pr(
        repo,
        result=_result(tmp_path),
        pr=_pr(files=["Dockerfile"]),
        signed_state="missing",
        check_state="success",
    )

    assert assessment.safety_level == "blocked"  # nosec B101
    assert any(  # nosec B101
        "generated commit is not verified: missing" in item
        for item in assessment.failures
    )


def test_xml_target_delta_warns(tmp_path: Path, monkeypatch) -> None:
    repo = load_manifest(
        _manifest(tmp_path, commit_paths=["Dockerfile", "example-aio.xml"])
    ).repo("example-aio")
    monkeypatch.setattr(safety, "release_notes_text", lambda _result: "Bug fixes")
    monkeypatch.setattr(
        safety,
        "_ref_file_text",
        lambda _repo, _path, ref: _xml(["8080"] if ref == "main" else ["8080", "9090"]),
    )

    assessment = safety.assess_upstream_pr(
        repo,
        result=_result(tmp_path),
        pr=_pr(files=["Dockerfile", "example-aio.xml"]),
        signed_state="verified",
        check_state="success",
    )

    assert assessment.safety_level == "warn"  # nosec B101
    assert assessment.config_delta == "example-aio.xml: +1 -0"  # nosec B101
    assert any(
        "Config Target delta" in item for item in assessment.warnings
    )  # nosec B101


def test_missing_manifest_required_target_blocks(tmp_path: Path, monkeypatch) -> None:
    repo = load_manifest(_manifest(tmp_path, required_targets=["REQUIRED_ENV"])).repo(
        "example-aio"
    )
    _write_xml(tmp_path / "example-aio.xml", targets=["8080"])
    monkeypatch.setattr(safety, "release_notes_text", lambda _result: "Bug fixes")

    assessment = safety.assess_upstream_pr(
        repo,
        result=_result(tmp_path),
        pr=_pr(files=["Dockerfile"]),
        signed_state="verified",
        check_state="success",
    )

    assert assessment.safety_level == "blocked"  # nosec B101
    assert any(
        "missing manifest-required" in item for item in assessment.failures
    )  # nosec B101


def test_release_note_keyword_warns(tmp_path: Path, monkeypatch) -> None:
    repo = load_manifest(_manifest(tmp_path)).repo("example-aio")
    _write_xml(tmp_path / "example-aio.xml", targets=["8080"])
    monkeypatch.setattr(
        safety, "release_notes_text", lambda _result: "Breaking config migration"
    )

    assessment = safety.assess_upstream_pr(
        repo,
        result=_result(tmp_path),
        pr=_pr(files=["Dockerfile"]),
        signed_state="verified",
        check_state="success",
    )

    assert assessment.safety_level == "warn"  # nosec B101
    assert any("breaking" in item for item in assessment.warnings)  # nosec B101


@pytest.mark.parametrize(
    "response",
    [
        pytest.param(404, id="not-found"),
        pytest.param(500, id="server-error"),
        pytest.param(403, id="rate-limit-403"),
        pytest.param(429, id="rate-limit-429"),
        pytest.param(urllib.error.URLError("offline"), id="network-error"),
        pytest.param(TimeoutError("timeout"), id="timeout"),
        pytest.param(
            b"<!DOCTYPE html><html>auth config</html>", id="html-api-response"
        ),
        pytest.param(b"{invalid json", id="invalid-json"),
        pytest.param([], id="not-a-release-object"),
        pytest.param({"message": "API rate limit exceeded"}, id="error-object"),
        pytest.param({"tag_name": "v1.0.0", "body": "Other release"}, id="wrong-tag"),
        pytest.param({"tag_name": "v1.1.0", "name": "Release"}, id="no-body"),
        pytest.param({"tag_name": "v1.1.0", "body": None}, id="null-body"),
        pytest.param({"tag_name": "v1.1.0", "body": ["notes"]}, id="non-string-body"),
        pytest.param({"tag_name": "v1.1.0", "body": ""}, id="empty-body"),
        pytest.param({"tag_name": "v1.1.0", "body": " \n "}, id="blank-body"),
        pytest.param(
            {"tag_name": "v1.1.0", "body": "\ufeff  <!DOCTYPE HTML><html>auth</html>"},
            id="html-document-in-body",
        ),
    ],
)
def test_release_notes_unavailable_never_fetches_webpage(
    tmp_path: Path, monkeypatch, response
) -> None:
    result = _result(tmp_path)
    calls = []

    def fake_urlopen(request, *, timeout):
        url = request.full_url if hasattr(request, "full_url") else request
        calls.append(url)
        if url == result.release_notes_url:
            return io.BytesIO(b"<!DOCTYPE html><html>auth migration config</html>")
        if isinstance(response, int):
            raise urllib.error.HTTPError(url, response, "API failure", {}, None)
        if isinstance(response, Exception):
            raise response
        return io.BytesIO(
            response if isinstance(response, bytes) else json.dumps(response).encode()
        )

    monkeypatch.setattr(safety.urllib.request, "urlopen", fake_urlopen)
    assert safety.release_notes_text(result) == ""  # nosec B101
    expected = ["https://api.github.com/repos/example/app/releases/tags/1.1.0"]
    if response not in (403, 429):
        expected.append("https://api.github.com/repos/example/app/releases/tags/v1.1.0")
    assert calls == expected  # nosec B101


@pytest.mark.parametrize(
    "url,version",
    [
        ("", "1.1.0"),
        ("https://example.invalid/releases", "1.1.0"),
        ("https://example.invalid/github.com/example/app/releases", "1.1.0"),
        ("https://github.com/example/app/releases", ""),
    ],
)
def test_release_notes_unsupported_source_is_link_only(
    tmp_path: Path, monkeypatch, url: str, version: str
) -> None:
    def unexpected_request(*args, **kwargs):
        pytest.fail("Unexpected HTTP request")

    monkeypatch.setattr(safety.urllib.request, "urlopen", unexpected_request)
    result = replace(_result(tmp_path), release_notes_url=url, latest_version=version)
    assert safety.release_notes_text(result) == ""  # nosec B101


@pytest.mark.parametrize("version", ["1.1.0", "v1.1.0"])
def test_release_notes_preserve_markdown_and_try_prefixed_tag(
    tmp_path: Path, monkeypatch, version: str
) -> None:
    markdown = "### Fixed\n- Bug fixes\n\n<details>More</details>\n\n```html\n<html>example</html>\n```"
    calls = []

    def fake_urlopen(request, *, timeout):
        url = request.full_url
        calls.append(url)
        if url.endswith("/1.1.0"):
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        return io.BytesIO(
            json.dumps({"tag_name": "v1.1.0", "name": None, "body": markdown}).encode()
        )

    monkeypatch.setattr(safety.urllib.request, "urlopen", fake_urlopen)
    result = replace(_result(tmp_path), latest_version=version)
    assert safety.release_notes_text(result) == markdown  # nosec B101
    expected = ["https://api.github.com/repos/example/app/releases/tags/v1.1.0"]
    if version == "1.1.0":
        expected.insert(
            0, "https://api.github.com/repos/example/app/releases/tags/1.1.0"
        )
    assert calls == expected  # nosec B101


@pytest.mark.parametrize(
    "page",
    [
        b"<!DOCTYPE html><html>auth config migration</html>",
        b"<!DOCTYPE html><html>Sign in</html>",
    ],
    ids=["false-positive-risk", "false-clean-scan"],
)
@pytest.mark.parametrize(
    "check_state,level", [("success", "warn"), ("failure", "blocked")]
)
def test_missing_release_notes_are_not_safety_evidence(
    tmp_path: Path, monkeypatch, page: bytes, check_state: str, level: str
) -> None:
    repo = load_manifest(_manifest(tmp_path)).repo("example-aio")
    _write_xml(tmp_path / "example-aio.xml", targets=["8080"])
    result = replace(_result(tmp_path), latest_version="v1.1.0")

    def fake_urlopen(request, *, timeout):
        if isinstance(request, str):
            return io.BytesIO(page)
        raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)

    monkeypatch.setattr(safety.urllib.request, "urlopen", fake_urlopen)
    assessment = safety.assess_upstream_pr(
        repo,
        result=result,
        pr=_pr(files=["Dockerfile"]),
        signed_state="verified",
        check_state=check_state,
    )

    assert assessment.safety_level == level  # nosec B101
    assert assessment.warnings == ("release notes could not be inspected",)  # nosec B101
    assert not any("release notes" in item for item in assessment.signals)  # nosec B101
    assert assessment.confidence == (0.60 if level == "warn" else 0.1)  # nosec B101


@pytest.mark.parametrize(
    "markdown,level",
    [
        ("### Fixed\n- Bug fixes", "ok"),
        ("### Changed\n- Breaking config migration", "warn"),
    ],
)
def test_verified_release_body_drives_safety_scan(
    tmp_path: Path, monkeypatch, markdown: str, level: str
) -> None:
    repo = load_manifest(_manifest(tmp_path)).repo("example-aio")
    _write_xml(tmp_path / "example-aio.xml", targets=["8080"])
    result = replace(_result(tmp_path), latest_version="v1.1.0")

    def fake_urlopen(request, *, timeout):
        return io.BytesIO(
            json.dumps(
                {"tag_name": "v1.1.0", "name": "Release", "body": markdown}
            ).encode()
        )

    monkeypatch.setattr(safety.urllib.request, "urlopen", fake_urlopen)
    assessment = safety.assess_upstream_pr(
        repo,
        result=result,
        pr=_pr(files=["Dockerfile"]),
        signed_state="verified",
        check_state="success",
    )

    assert assessment.safety_level == level  # nosec B101
    if level == "warn":
        assert assessment.warnings == (  # nosec B101
            "release notes mention review keyword(s): breaking, config, migration",
        )
    else:
        assert (
            "release notes scanned without configured risk keywords"
            in assessment.signals
        )  # nosec B101


def test_unexpected_file_blocks(tmp_path: Path, monkeypatch) -> None:
    repo = load_manifest(_manifest(tmp_path)).repo("example-aio")
    _write_xml(tmp_path / "example-aio.xml", targets=["8080"])
    monkeypatch.setattr(safety, "release_notes_text", lambda _result: "Bug fixes")

    assessment = safety.assess_upstream_pr(
        repo,
        result=_result(tmp_path),
        pr=_pr(files=["Dockerfile", "rootfs/start.sh"]),
        signed_state="verified",
        check_state="success",
    )

    assert assessment.safety_level == "blocked"  # nosec B101
    assert any(
        "unexpected upstream PR file" in item for item in assessment.failures
    )  # nosec B101


def test_notify_only_update_is_manual(tmp_path: Path) -> None:
    repo = load_manifest(_manifest(tmp_path)).repo("example-aio")

    assessment = safety.assess_upstream_pr(
        repo,
        result=_result(tmp_path, strategy="notify"),
        pr=None,
    )

    assert assessment.safety_level == "manual"  # nosec B101
    assert (
        assessment.next_action == "manual triage required before source PR"
    )  # nosec B101


def _manifest(
    tmp_path: Path,
    *,
    commit_paths: list[str] | None = None,
    required_targets: list[str] | None = None,
    integration_args: str = "",
) -> Path:
    validation = ""
    if required_targets is not None:
        validation = "\n    validation:\n      required_targets:\n" + "".join(
            f"        - {target}\n" for target in required_targets
        )
    else:
        validation = "\n    validation:\n      required_targets:\n        - 8080\n"
    paths = commit_paths or ["Dockerfile"]
    path_lines = "".join(f"      - {path}\n" for path in paths)
    integration_line = (
        f"    integration_pytest_args: {integration_args}\n" if integration_args else ""
    )
    manifest = tmp_path / "fleet.yml"
    manifest.write_text(f"""
owner: wgross19
repos:
  example-aio:
    path: {tmp_path}
    public: true
    app_slug: example-aio
    image_name: wgross19/example-aio
    docker_cache_scope: example-aio-image
    pytest_image_tag: example-aio:pytest
{integration_line.rstrip()}
    upstream_commit_paths:
{path_lines}
    catalog_assets:
      - source: example-aio.xml
        target: example-aio.xml
{validation}
""")
    (tmp_path / "Dockerfile").write_text("ARG UPSTREAM_VERSION=1.1.0\n")
    return manifest


def _result(tmp_path: Path, *, strategy: str = "pr") -> UpstreamMonitorResult:
    return UpstreamMonitorResult(
        repo="example-aio",
        component="aio",
        name="Example",
        strategy=strategy,
        source="github-tags",
        current_version="1.0.0",
        latest_version="1.1.0",
        current_digest="",
        latest_digest="",
        version_update=True,
        digest_update=False,
        dockerfile=tmp_path / "Dockerfile",
        version_key="UPSTREAM_VERSION",
        digest_key="",
        release_notes_url="https://github.com/example/app/releases",
    )


def _pr(
    *,
    files: list[str],
    checks: list[dict[str, str]] | None = None,
) -> dict[str, object]:
    return {
        "number": 1,
        "baseRefName": "main",
        "headRefName": "codex/upstream-example-aio-1.1.0",
        "files": [{"path": path} for path in files],
        "statusCheckRollup": (
            [_check("aio-fleet / required", "SUCCESS")] if checks is None else checks
        ),
    }


def _check(name: str, conclusion: str) -> dict[str, str]:
    return {"name": name, "status": "COMPLETED", "conclusion": conclusion}


def _write_xml(path: Path, *, targets: list[str]) -> None:
    path.write_text(_xml(targets))


def _xml(targets: list[str]) -> str:
    configs = "\n".join(
        f'  <Config Name="{target}" Target="{target}" Type="Variable" />'
        for target in targets
    )
    return f'<?xml version="1.0"?><Container>{configs}</Container>'
