import json

import pytest

from aio_fleet import fastcrw_probe as probe


def volumes():
    return [
        {"Destination": path, "Type": "volume", "Name": name}
        for path, name in [("/config", "first"), ("/data", "second")]
    ]


def test_distinct_volumes():
    probe.check_volumes(volumes())


@pytest.mark.parametrize(
    "change",
    [
        {"Name": "first"},
        {"Name": ""},
        {"Type": "bind"},
        {"Destination": "/config"},
        {"Destination": "/unrelated"},
    ],
)
def test_ambiguous_storage(change):
    mounts = volumes()
    mounts[1].update(change)
    with pytest.raises(RuntimeError):
        probe.check_volumes(mounts)


def test_incomplete_or_duplicated():
    for mounts in ([], volumes()[:1], volumes() * 2):
        with pytest.raises(RuntimeError):
            probe.check_volumes(mounts)


@pytest.mark.parametrize(
    "runner,host", [("self-hosted", ""), ("github-hosted", "tcp://other")]
)
def test_no_external_copy(monkeypatch, runner, host):
    monkeypatch.setenv("RUNNER_ENVIRONMENT", runner)
    monkeypatch.setenv("DOCKER_HOST", host)
    with pytest.raises(RuntimeError, match="hosted runner"):
        probe.restore_fixture("old", "candidate")


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "version",
        "capabilities",
        "notification",
        "status",
        "id",
        "boolean",
        "error",
        "missing",
        "duplicate",
        "tool_error",
        "unstructured",
        "no_schema",
        "disagree",
        "invalid_json",
        "claimed_schema",
        "search",
        "search_diagnostic",
        "rest_diagnostic",
        "render",
        "success",
        "static_error",
        "static_rendered",
        "static_type",
    ],
)
@pytest.mark.parametrize("saved_key", [None, "synthetic"])
def test_mcp_handshake_and_results(monkeypatch, fault, saved_key):
    methods = []
    row = {"title": "OrbitalFixture572", "url": "https://example.org/orbital"}
    valid = {"success": True, "data": {"results": [row]}}
    diagnostic = {"success": True, "data": {"results": [], "diagnostic": row["title"]}}

    def docker(*args):
        assert args[:3] == ("exec", "trial", "curl")
        assert ("Authorization: Bearer synthetic" in args) == bool(saved_key)
        params = json.loads(args[args.index("-d") + 1])
        if args[-1].endswith("/v1/search"):
            return json.dumps(diagnostic if fault == "rest_diagnostic" else valid)
        if args[-1].endswith("/v1/scrape"):
            if not params["renderJs"]:
                markdown = {
                    "static_type": ["FlightMarker223"],
                    "static_rendered": "FlightMarker223 DynamicMarker917",
                }.get(fault, "FlightMarker223")
                return json.dumps(
                    {"success": fault != "static_error", "data": {"markdown": markdown}}
                )
            return json.dumps(
                {
                    "success": True,
                    "data": {"markdown": "FlightMarker223 DynamicMarker917"},
                }
            )
        assert args[-1] == "http://127.0.0.1:3000/mcp"
        assert "MCP-Protocol-Version: 2025-06-18" in args
        method = params["method"]
        methods.append(method)
        if method == "notifications/initialized":
            assert "id" not in params
            return "200" if fault == "notification" else "202"
        if method == "initialize":
            result = {
                "protocolVersion": "old" if fault == "version" else probe.MCP_VERSION,
                "capabilities": {} if fault == "capabilities" else {"tools": {}},
            }
        elif method == "tools/list":
            names = ["crw_scrape", "crw_search"]
            if fault == "missing":
                names.pop()
            if fault == "duplicate":
                names.append("crw_search")
            result = {"tools": [{"name": name} for name in names]}
            for desc in result["tools"]:
                if (
                    desc["name"] == "crw_search" and fault != "no_schema"
                ) or fault == "claimed_schema":
                    desc["outputSchema"] = {"type": "object"}
        else:
            assert method == "tools/call"
            request = params["params"]
            if request["name"] == "crw_search":
                assert request["arguments"]["query"] == "orbital"
                data = valid.copy()
                if fault == "search":
                    data["data"] = {"results": []}
                if fault == "search_diagnostic":
                    data = diagnostic
            else:
                assert request["name"] == "crw_scrape"
                assert request["arguments"]["url"] == "http://fixture/article"
                assert request["arguments"]["renderJs"] is True
                data = {
                    "markdown": "FlightMarker223"
                    if fault == "render"
                    else "FlightMarker223 DynamicMarker917"
                }
            data["success"] = fault != "success"
            result = {
                "isError": fault == "tool_error",
                "content": [
                    {
                        "type": "text",
                        "text": "bad" if fault == "invalid_json" else json.dumps(data),
                    }
                ],
            }
            if request["name"] == "crw_search" and fault != "unstructured":
                result["structuredContent"] = {} if fault == "disagree" else data
        doc = {
            "jsonrpc": "2.0",
            "id": True if fault == "boolean" else 9 if fault == "id" else params["id"],
            "result": result,
        }
        if fault == "error":
            doc["error"] = {"code": -1}
        return json.dumps(doc) + ("\n503" if fault == "status" else "\n200")

    monkeypatch.setattr(probe, "docker", docker)
    if fault:
        message = "static" if fault.startswith("static_") else "MCP"
        if fault == "rest_diagnostic":
            message = "search"
        with pytest.raises(RuntimeError, match=message):
            probe.verify("trial", "http://fixture", saved_key=saved_key)
    else:
        probe.verify("trial", "http://fixture", saved_key=saved_key)
        assert methods == [
            "initialize",
            "notifications/initialized",
            "tools/list",
            "tools/call",
            "tools/call",
        ]


@pytest.mark.parametrize(
    "fault",
    [None, "unauthenticated", "wrong_key", "provider", "error", "scrape", "render"],
)
def test_keyed_without_search(monkeypatch, fault):
    calls = []

    def docker(*args):
        calls.append(args[-1])
        if len(calls) <= 2:
            assert ("Authorization: Bearer invalid-fixture" in args) == (
                len(calls) == 2
            )
            if (len(calls) == 1 and fault == "unauthenticated") or (
                len(calls) == 2 and fault == "wrong_key"
            ):
                return "{}\n200"
            return "{}\n401"
        assert "Authorization: Bearer trial" in args
        if args[-1].endswith("/search"):
            if fault == "error":
                return '{"success":false,"errorCode":"unavailable"}\n503'
            return '{"success":false,"errorCode":"search_disabled"}\n' + (
                "200" if fault == "provider" else "503"
            )
        if fault == "render":
            return '{"success":true,"data":{"markdown":"FlightMarker223"}}\n200'
        return (
            '{"success":true,"data":{"markdown":"FlightMarker223 DynamicMarker917"}}\n'
            + ("401" if fault == "scrape" else "200")
        )

    monkeypatch.setattr(probe, "docker", docker)
    if fault:
        with pytest.raises(RuntimeError):
            probe.verify("trial", "http://fixture", api_key="trial")
    else:
        probe.verify("trial", "http://fixture", api_key="trial")
        assert [url.rsplit("/", 1)[1] for url in calls] == [
            "scrape",
            "scrape",
            "search",
            "scrape",
        ]


@pytest.mark.parametrize(
    "fault",
    [None, "missing", "incorrect", "first", "second", "fixture", "diagnostic", "url"],
)
def test_history_requires_both_original_keys_and_rejects_unknown(monkeypatch, fault):
    observed = []

    def docker(*args):
        token = next(
            (a.split()[-1] for a in args if a.startswith("Authorization:")), "missing"
        )
        observed.append(token)
        if token in ("missing", "invalid-fixture"):
            return (
                "{}\n200"
                if fault == ("missing" if token == "missing" else "incorrect")
                else "{}\n401"
            )
        if token == fault:
            return "{}\n401"
        row = {"title": "OrbitalFixture572", "url": "https://example.org/orbital"}
        if fault == "url":
            row["url"] = "https://example.org/other"
        data = {"results": [row]}
        if fault == "diagnostic":
            data = {"results": [], "diagnostic": "OrbitalFixture572"}
        return (
            json.dumps({"success": True, "data": [] if fault == "fixture" else data})
            + "\n200"
        )

    monkeypatch.setattr(probe, "docker", docker)
    if fault:
        with pytest.raises(RuntimeError):
            probe.protected_search("trial", ["first", "second"])
    else:
        probe.protected_search("trial", ["first", "second"])
        assert observed == ["missing", "invalid-fixture", "first", "second"]


def test_all_public_manifests_use_named_and_anonymous_paths(monkeypatch):
    calls = []
    monkeypatch.setattr(probe, "docker", lambda *args: "config")
    monkeypatch.setattr(
        probe,
        "exercise",
        lambda candidate, version, ref, **kwargs: calls.append((ref, kwargs["legacy"])),
    )
    probe.main()
    assert len(set(probe.PRIOR.values())) == 8
    assert len(calls) == 18
    for digest in probe.PRIOR.values():
        assert [
            legacy for ref, legacy in calls if ref == "dub19/fastcrw-aio@" + digest
        ] == [False, True]
