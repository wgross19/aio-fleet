"""Exercise the protected path offline, including the real HTTP call boundaries."""

import io
import json
from contextlib import contextmanager
from types import SimpleNamespace
from urllib.parse import unquote

import pytest
from test_release_gate import inputs

from aio_fleet import base_enrollment as b
from aio_fleet.promotion import Hold


class Response(io.BytesIO):
    def __init__(self, status, data=b"", **headers):
        super().__init__(data if isinstance(data, bytes) else json.dumps(data).encode())
        self.status = status
        self.headers = headers

    def getheader(self, key):
        return self.headers.get(key)


PACKAGE_404 = {
    "message": "Package not found.",
    "status": "404",
    "documentation_url": "https://docs.github.com/rest/packages/packages#get-a-package-for-a-user",
}


@pytest.fixture
def case(tmp_path, monkeypatch):
    env, live = inputs()
    workflow = b.gate.BASE_ENROLLMENT
    env["GITHUB_WORKFLOW_REF"] = f"{b.gate.REPOSITORY}/{workflow}@refs/heads/main"
    run = live["/actions/runs/42"]
    run["path"] = workflow
    metadata = {
        "id": 5,
        "name": "aio-base",
        "package_type": "container",
        "visibility": "private",
        "owner": {"login": "wgross19", "id": b.gate.OWNER},
        "repository": {"id": b.gate.FLEET_ID, "full_name": b.gate.REPOSITORY},
    }
    layers = [bytes([n]) for n in range(9)]
    children = [b"manifest" + bytes([n]) for n in range(4)]
    index = json.dumps(
        {
            "manifests": [
                {"digest": b.digest(raw), "mediaType": b.registry.MANIFEST}
                for raw in children
            ]
        }
    ).encode()
    objects = {b.digest(raw)[7:]: raw for raw in layers + children + [index]}
    root = tmp_path / "blobs/sha256"
    root.mkdir(parents=True)
    for key, blob in objects.items():
        (root / key).write_bytes(blob)
    report = {
        "original_result": "failed",
        "index": b.digest(index),
        "archive": [b.recovery.ARCHIVE, b.recovery.ARCHIVE_SIZE],
        "objects": 14,
    }
    state = SimpleNamespace(
        run=run,
        env=env,
        live=live,
        package=metadata,
        report=report,
        index=index,
        linked=False,
        missing=(404, {"message": "Not Found"}),
        registry_missing=(404, {"errors": [{"code": "NAME_UNKNOWN"}]}),
        registry_headers={},
        session="uploads/session",
        stored={},
        writes=[],
        grants=[],
        tags={},
        lost=None,
        changed=None,
        fault=None,
        keys=list(objects),
        readback=set(),
    )

    def select(operation, stage="preflight"):
        review = b.REVIEW[operation]
        pin = b.PIN if operation != "inspect" else ""
        env.update(
            OPERATION=operation, STAGE=stage, OWNER_REVIEW=review, EXPECTED_INDEX=pin
        )
        run["display_title"] = f"Base {operation} / {review} / {pin or 'inspect'}"

    @contextmanager
    def checked(blobs):
        assert blobs == objects
        yield b"", report, tmp_path, index

    def github(path, token):
        assert token == "workflow"
        return live[path.removeprefix("/repos/" + b.gate.REPOSITORY)]

    def source(name, tag, host):
        assert (
            host == "registry-1.docker.io"
            and name == "aio-base"
            and tag in (b.TAG, "latest")
        )
        return b.PIN if tag != state.changed else "unknown"

    @contextmanager
    def response(host, method, path, headers, body=None):
        if host == b.public.API:
            assert (
                method == "GET"
                and path == b.DETAIL
                and headers["Authorization"] == "Bearer workflow"
            )
            yield Response(200, metadata) if state.linked else Response(*state.missing)
            return
        assert host == "ghcr.io"
        if path.startswith("/token?"):
            assert method == "GET" and headers["Authorization"].startswith("Basic ")
            scope = unquote(path).split("scope=")[1]
            state.grants.append(scope)
            assert scope in (
                "repository:wgross19/aio-base:pull",
                "repository:wgross19/aio-base:pull,push",
            )
            yield Response(200, {"token": "session"})
            return
        assert headers["Authorization"] == "Bearer session"
        assert path.startswith(b.Overlay.prefix)
        kind, ref = path.removeprefix(b.Overlay.prefix).split("/", 1)
        if method == "GET":
            if kind == "tags":
                if state.fault == "hidden":
                    yield Response(403)
                elif state.linked:
                    yield Response(200, {"name": b.NAME, "tags": list(state.tags)})
                else:
                    yield Response(*state.registry_missing, **state.registry_headers)
                    if state.fault == "race":
                        state.linked = True
            elif ref.startswith("sha256:"):
                state.readback.add(ref[7:])
                yield Response(200, state.stored[ref[7:]])
            elif ref in state.tags:
                yield Response(200, state.tags[ref])
            else:
                yield Response(404, {"errors": [{"code": "MANIFEST_UNKNOWN"}]})
        elif method == "HEAD":
            assert kind == "blobs"
            yield Response(404)
        elif method == "POST":
            assert kind == "blobs" and ref == "uploads/"
            yield Response(202, Location=b.Overlay.prefix + "blobs/" + state.session)
            if state.fault == "revoke":
                live["/actions/runs/42/approvals"].clear()
        else:
            assert method == "PUT"
            if kind == "blobs":
                raw = body.read()
                assert ref == state.session + "?digest=" + b.digest(raw)
            else:
                assert kind == "manifests"
                state.linked = state.fault != "invisible-after-first-manifest"
                raw = body
                if ref in (b.TAG, "latest"):
                    assert ref not in state.tags
                    state.tags[ref] = raw
                else:
                    assert ref == b.digest(raw)
            state.writes.append(ref)
            state.stored[b.digest(raw)[7:]] = raw
            if ref == state.lost:
                raise Hold("lost acknowledgement")
            yield Response(201)

    monkeypatch.setattr(b, "PIN", b.digest(index))
    monkeypatch.setattr(b.base, "PREVIOUS", b.PIN)
    monkeypatch.setattr(b.gate, "check_root", lambda: None)
    monkeypatch.setattr(b.public, "github", github)
    monkeypatch.setattr(b.public, "pull", source)
    monkeypatch.setattr(b.registry, "_response", response)
    monkeypatch.setattr(b.recovery, "unpack", lambda path: objects)
    monkeypatch.setattr(b.recovery, "checked", checked)
    state.select = select
    state.execute = lambda: b.enroll(tmp_path, env, "workflow")
    select("inspect")
    return state


@pytest.mark.parametrize("message", [{"message": "Not Found"}, PACKAGE_404])
def test_two_separate_reviews_and_default_read_only(case, message):
    case.missing = 404, message
    for name in ("OPERATION", "STAGE", "OWNER_REVIEW", "EXPECTED_INDEX"):
        case.env.pop(name)
    assert "Unlisted" in case.execute()
    case.select("version")
    case.live["/actions/runs/42/approvals"][0]["state"] = "pending"
    assert "Unlisted" in case.execute()
    assert not case.writes and case.grants == ["repository:wgross19/aio-base:pull"]
    case.live["/actions/runs/42/approvals"][0]["state"] = "approved"
    case.select("version", "apply")
    case.execute()
    assert len(case.writes) == 14 and case.tags == {b.TAG: case.index}
    assert case.readback == set(case.keys)
    case.select("latest")
    case.execute()
    assert len(case.writes) == 14 and case.grants[-1].endswith(":pull")
    case.select("latest", "apply")
    case.execute()
    assert case.writes[14:] == ["latest"]
    case.select("inspect")
    case.execute()
    assert len(case.writes) == 15 and case.grants[-1].endswith(":pull")


@pytest.mark.parametrize("prefix", ["", "13."])
def test_ghcr_session_uses_returned_path_and_rechecks_authority(case, capsys, prefix):
    case.session = "upload/" + prefix + "7894b684-6e1f-4a8a-abb1-9d28178bceaf"
    case.select("version", "apply")
    case.fault = "revoke"
    with pytest.raises(Hold, match="approval"):
        case.execute()
    assert not case.writes
    assert case.session not in capsys.readouterr().out


@pytest.mark.parametrize("prefix", ["", "1.", "13."])
def test_ghcr_version_recovery_with_singular_session(case, capsys, prefix):
    case.session = "upload/" + prefix + "7894b684-6e1f-4a8a-abb1-9d28178bceaf"
    case.select("version", "apply")
    case.execute()
    assert len(case.writes) == 14 and case.tags == {b.TAG: case.index}
    assert case.readback == set(case.keys)
    assert case.session not in capsys.readouterr().out


def test_unlisted_package_is_only_a_hold(case):
    case.missing = 404, PACKAGE_404
    assert case.execute() == "Unlisted to Fleet. Hold for complete owner inventory."
    for op, stage in (("latest", "preflight"), ("latest", "apply")):
        case.select(op, stage)
        with pytest.raises(Hold):
            case.execute()
    case.select("version", "apply")
    case.env["OWNER_REVIEW"] = "none"
    with pytest.raises(Hold):
        case.execute()
    case.select("version", "apply")
    case.live["/actions/runs/42/approvals"] = []
    with pytest.raises(Hold):
        case.execute()
    assert not case.writes and not case.grants


@pytest.mark.parametrize("tag", [b.TAG, "latest"])
def test_version_preflight_stops_on_visible_tag_without_push(case, tag):
    case.select("version")
    case.tags[tag] = case.index
    with pytest.raises(Hold, match="Unexpected base manifest"):
        case.execute()
    assert case.grants == ["repository:wgross19/aio-base:pull"]
    assert not case.writes


def test_version_preflight_refuses_ambiguous_empty_registry(case):
    case.select("version")
    case.registry_missing = (200, {"name": b.NAME, "tags": []})
    with pytest.raises(Hold, match="Cannot inspect GHCR tags"):
        case.execute()
    assert not case.writes and case.grants == ["repository:wgross19/aio-base:pull"]


def test_recovery_progress_never_logs_session_or_body(case, capsys):
    case.select("version", "apply")
    case.lost = b.TAG
    with pytest.raises(Hold):
        case.execute()
    output = capsys.readouterr().out
    assert "start upload HTTP 202" in output
    assert "complete upload HTTP 201" in output
    assert "write manifest" in output
    for private in ("session", "digest=", "Bearer", "Basic", "sha256:", "uploads/"):
        assert private not in output


@pytest.mark.parametrize("allowed", [True, False])
def test_cli_reports_only_known_hold_categories(monkeypatch, capsys, allowed):
    def fail(*args):
        raise Hold("Unexpected upload location" if allowed else "secret URL")

    monkeypatch.setattr(b, "enroll", fail)
    monkeypatch.setenv("GH_TOKEN", "secret token")
    monkeypatch.setattr("sys.argv", ["base_enrollment", "bundle"])
    with pytest.raises(SystemExit, match="Enrollment held"):
        b.main()
    output = capsys.readouterr()
    assert ("rejected upload location" in output.out) is allowed
    assert "secret" not in output.out + output.err


@pytest.mark.parametrize(
    "status, data",
    [
        (401, PACKAGE_404),
        (403, PACKAGE_404),
        (429, PACKAGE_404),
        (500, PACKAGE_404),
        (404, {"message": "Package not found."}),
        (404, {**PACKAGE_404, "status": "403"}),
        (404, {**PACKAGE_404, "message": "Access denied"}),
        (404, {**PACKAGE_404, "name": "aio-base"}),
        (404, {"message": "Not Found", "status": "500"}),
        (404, {"message": "Not Found", "status": None}),
        (404, {"message": "Not Found", "visibility": "private"}),
        (404, b'{"message":"Access denied","message":"Not Found"}'),
        (404, []),
    ],
)
def test_unrecognized_package_response_cannot_enable_enrollment(case, status, data):
    case.missing = status, data
    for op, stage in (("inspect", "preflight"), ("version", "apply")):
        case.select(op, stage)
        with pytest.raises(Hold):
            case.execute()
    assert not case.writes and not case.grants


@pytest.mark.parametrize(
    "status,body",
    [
        (200, {"name": b.NAME, "tags": []}),
        (200, {"name": b.NAME, "tags": [b.TAG]}),
        (404, {"errors": [{"code": "NAME_UNKNOWN"}], "tags": []}),
        (404, {"errors": [{"code": "NAME_UNKNOWN"}, {"code": "DENIED"}]}),
        (404, {"errors": [{"code": "MANIFEST_UNKNOWN"}]}),
        (404, {"errors": [{"code": "NAME_UNKNOWN", "tags": []}]}),
        (404, {"message": "Not Found"}),
        (404, {"errors": [None]}),
        (404, {"errors": []}),
        (403, {"errors": [{"code": "NAME_UNKNOWN"}]}),
    ],
)
def test_unlisted_metadata_requires_explicit_unknown_registry_name(case, status, body):
    case.missing = 404, PACKAGE_404
    case.registry_missing = status, body
    case.select("version", "apply")
    with pytest.raises(Hold):
        case.execute()
    assert not case.writes and not case.stored


def test_unlisted_registry_must_not_offer_another_page(case):
    case.registry_headers["Link"] = "more"
    case.select("version", "apply")
    with pytest.raises(Hold):
        case.execute()
    assert not case.writes


def test_first_child_requires_private_package_readback_before_more_writes(case):
    case.select("version", "apply")
    case.fault = "invisible-after-first-manifest"
    with pytest.raises(Hold):
        case.execute()
    children = [ref for ref in case.writes if ref.startswith("sha256:")]
    assert len(children) == 1 and not case.tags


@pytest.mark.parametrize("stage", ["version", "latest"])
def test_lost_reply_only_reinspect(case, stage):
    case.select("version", "apply")
    if stage == "latest":
        case.execute()
        case.select("latest", "apply")
    case.lost = b.TAG if stage == "version" else "latest"
    with pytest.raises(Hold, match="lost"):
        case.execute()
    writes = list(case.writes)
    with pytest.raises(Hold):
        case.execute()
    case.select("inspect")
    case.readback.clear()
    case.execute()
    assert case.writes == writes and case.readback == set(case.keys)


@pytest.mark.parametrize("n", range(14))
def test_each_retained_object_must_match_before_latest(case, n):
    case.select("version", "apply")
    case.execute()
    case.stored[case.keys[n]] = b"changed"
    case.select("latest", "apply")
    with pytest.raises(Hold):
        case.execute()
    assert "latest" not in case.tags


@pytest.mark.parametrize(
    "fault",
    [
        "title",
        "review",
        "pin",
        "foreign",
        "head",
        "actor",
        "approval",
        "revoke",
        "race",
        "hidden",
        "payload",
        "inspect",
        "unknown",
        b.TAG,
        "latest",
    ],
)
def test_refuse_unverified_writes(case, fault):
    case.select("version", "apply")
    if fault == "title":
        case.run["display_title"] = "other"
    elif fault == "review":
        case.env["OWNER_REVIEW"] = "none"
    elif fault == "pin":
        case.env["EXPECTED_INDEX"] = "other"
    elif fault == "foreign":
        case.env["GITHUB_WORKFLOW_REF"] = "other"
    elif fault == "head":
        case.live["/git/ref/heads/main"]["object"]["sha"] = "0" * 40
    elif fault == "actor":
        case.env["GITHUB_ACTOR_ID"] = "1"
    elif fault == "approval":
        case.live["/actions/runs/42/approvals"] = []
    elif fault == "payload":
        case.report["archive"] = ["bad", 123]
    elif fault == "inspect":
        case.select("inspect", "apply")
    elif fault == "unknown":
        case.env["STAGE"] = "other"
    elif fault in ("race", "revoke", "hidden"):
        case.fault = fault
    else:
        case.changed = fault
    with pytest.raises(Hold):
        case.execute()
    assert not case.writes


@pytest.mark.parametrize(
    "fault", ["public", "owner", "link", "extra", "conflict", "missing"]
)
def test_no_repair_of_private_conflicts(case, fault):
    case.select("version", "apply")
    case.execute()
    if fault == "public":
        case.package["visibility"] = "public"
    if fault == "owner":
        case.package["owner"]["id"] = 1
    if fault == "link":
        case.package["repository"]["id"] = 1
    if fault == "extra":
        case.tags["unexpected"] = case.index
    if fault == "conflict":
        case.tags[b.TAG] = b"different"
    if fault == "missing":
        case.linked = False
    case.select("latest", "apply")
    with pytest.raises(Hold):
        case.execute()
    assert len(case.writes) == 14
