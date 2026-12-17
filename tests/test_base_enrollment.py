"""Exercise the protected path offline, including the real HTTP call boundaries."""

import hashlib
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
    live["/actions/workflows/aio-base.yml"] = {
        "path": ".github/workflows/aio-base.yml",
        "state": "disabled_manually",
    }
    outputs = tmp_path / "output"
    env["GITHUB_OUTPUT"] = str(outputs)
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
        linked=True,
        layers=layers,
        children=[b.digest(raw) for raw in children],
        objects=objects,
        anonymous=401,
        version_headers={},
        version_status=200,
        edit_versions=lambda rows: rows,
        tag_report=None,
        outputs=outputs,
        missing=(404, {"message": "Not Found"}),
        registry_headers={},
        stored={b.digest(raw)[7:]: raw for raw in layers + children[:1]},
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
        if stage == "apply":
            n = sum(pin[7:] in state.stored for pin in state.children + [b.PIN])
            env["EXPECTED_INVENTORY"] = b.Inventory(
                tuple(range(10, 10 + n)), frozenset(state.tags)
            ).fingerprint()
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
            assert method == "GET" and headers["Authorization"] == "Bearer workflow"
            if path == b.DETAIL:
                yield (
                    Response(200, metadata)
                    if state.linked
                    else Response(*state.missing)
                )
            else:
                assert path == b.DETAIL + "/versions?per_page=100"
                rows = [
                    {
                        "id": n,
                        "name": pin,
                        "metadata": {
                            "package_type": "container",
                            "container": {
                                "tags": list(state.tags) if pin == b.PIN else []
                            },
                        },
                    }
                    for n, pin in enumerate(state.children + [b.PIN], 10)
                    if pin[7:] in state.stored
                ]
                yield Response(
                    state.version_status,
                    state.edit_versions(rows[::-1]),
                    **state.version_headers,
                )
            return
        assert host == "ghcr.io"
        if path.startswith("/token?"):
            assert method == "GET"
            scope = unquote(path).split("scope=")[1]
            if "Authorization" not in headers:
                assert scope == "repository:wgross19/aio-base:pull"
                yield Response(state.anonymous)
                return
            assert headers["Authorization"].startswith("Basic ")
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
                report = state.tag_report or {
                    "name": b.NAME,
                    "tags": list(state.tags) or None,
                }
                yield Response(
                    403 if state.fault == "hidden" else 200,
                    report,
                    **state.registry_headers,
                )
                if state.fault == "revoke":
                    live["/actions/runs/42/approvals"].clear()
                if state.fault == "race":
                    state.package["visibility"] = "public"
            elif ref.startswith("sha256:") and ref[7:] in state.stored:
                state.readback.add(ref[7:])
                yield Response(200, state.stored[ref[7:]])
            elif ref in state.tags:
                yield Response(200, state.tags[ref])
            else:
                yield Response(404, {"errors": [{"code": "MANIFEST_UNKNOWN"}]})
        else:
            assert method == "PUT" and kind == "manifests"
            assert objects[b.digest(body)[7:]] == body
            if ref in (b.TAG, "latest"):
                assert ref not in state.tags and body == index
                state.tags[ref] = body
            else:
                assert ref == b.digest(body) and ref[7:] not in state.stored
            state.writes.append(ref)
            state.stored[b.digest(body)[7:]] = body
            if ref == state.lost:
                raise Hold("lost acknowledgement")
            if state.fault == "invisible":
                state.linked = False
            if state.fault == "anonymous":
                state.anonymous = 200
            if state.fault == "cancel":
                live["/actions/runs/42/approvals"].clear()
            if state.fault == "republish":
                live["/actions/workflows/aio-base.yml"]["state"] = "active"
            if state.fault == "replace":
                state.stored[state.keys[0]] = b"wrong"
            if state.fault == "extra":
                state.tags["other"] = index
            yield Response(201)

    monkeypatch.setattr(
        b, "ANCHOR", hashlib.sha256(f"5:10:{state.children[0]}".encode()).hexdigest()
    )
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


def test_two_separate_reviews_and_default_read_only(case):
    for name in ("OPERATION", "STAGE", "OWNER_REVIEW", "EXPECTED_INDEX"):
        case.env.pop(name)
    assert "1 of 4 children, 9 blobs, no tags" in case.execute()
    assert not case.outputs.exists() and case.readback == set(case.keys[:10])
    case.select("version")
    case.live["/actions/runs/42/approvals"][0]["state"] = "pending"
    case.execute()
    assert not case.writes and case.grants == ["repository:wgross19/aio-base:pull"] * 2
    case.select("version", "apply")
    assert (
        case.outputs.read_text() == "inventory=" + case.env["EXPECTED_INVENTORY"] + "\n"
    )
    with pytest.raises(Hold, match="approval"):
        case.execute()
    assert not case.writes
    case.live["/actions/runs/42/approvals"][0]["state"] = "approved"
    case.execute()
    assert case.writes == case.children[1:] + [b.TAG] and case.tags == {
        b.TAG: case.index
    }
    assert case.readback == set(case.keys)
    case.select("latest")
    case.execute()
    assert len(case.writes) == 4 and case.grants[-1].endswith(":pull")
    case.select("latest", "apply")
    assert (
        case.outputs.read_text().splitlines()[-1]
        == "inventory=" + case.env["EXPECTED_INVENTORY"]
    )
    case.execute()
    assert case.writes[4:] == ["latest"]
    case.select("inspect")
    assert "Verified private GHCR overlay" in case.execute()
    assert len(case.writes) == 5 and case.grants[-1].endswith(":pull")


@pytest.mark.parametrize("n", range(10))
@pytest.mark.parametrize("missing", [True, False])
def test_every_original_object_must_match_before_any_write(case, n, missing):
    case.select("version", "apply")
    if missing:
        del case.stored[case.keys[n]]
    else:
        case.stored[case.keys[n]] = b"incorrect"
    with pytest.raises(Hold):
        case.execute()
    assert not case.writes


@pytest.mark.parametrize("n", [1, 2, 3])
def test_lost_child_reply_requires_new_inventory_before_resume(case, n):
    case.select("version", "apply")
    case.lost = case.children[n]
    with pytest.raises(Hold, match="lost"):
        case.execute()
    with pytest.raises(Hold, match="after preflight"):
        case.execute()
    assert case.writes == case.children[1 : n + 1]
    case.select("inspect")
    assert f"{n + 1} of 4" in case.execute()
    case.select("version")
    case.execute()
    case.select("version", "apply")
    case.execute()
    assert case.writes == case.children[1:] + [b.TAG]


@pytest.mark.parametrize(
    "fault", ["invisible", "anonymous", "cancel", "republish", "replace", "extra"]
)
def test_recheck_after_every_new_child(case, fault):
    case.select("version", "apply")
    case.fault = fault
    with pytest.raises(Hold):
        case.execute()
    assert case.writes == case.children[1:2] and not case.tags.get(b.TAG)


@pytest.mark.parametrize("op", ["version", "latest"])
def test_removed_or_changed_preflight_evidence_blocks_writes(case, op):
    if op == "latest":
        case.select("version", "apply")
        case.execute()
    case.select(op, "apply")
    before = list(case.writes)
    case.env.pop("EXPECTED_INVENTORY")
    with pytest.raises(Hold, match="after preflight"):
        case.execute()
    case.env["EXPECTED_INVENTORY"] = "0" * 64
    with pytest.raises(Hold, match="after preflight"):
        case.execute()
    assert case.writes == before


@pytest.mark.parametrize(
    "method,path",
    [
        ("POST", "blobs/uploads/"),
        ("PUT", "blobs/upload/123"),
        ("DELETE", "manifests/latest"),
        ("PUT", "manifests/latest"),
        ("PUT", "manifests/" + b.TAG),
        ("PUT", "manifests/unknown"),
    ],
)
def test_request_boundary_rejects_every_unplanned_write(case, method, path):
    def check():
        pin = case.children[1]
        return pin, case.objects[pin[7:]], b.registry.MANIFEST

    target = b.Overlay("workflow", "version", check, case.objects)
    with pytest.raises(Hold, match="Unapproved"):
        target.request(method, path, case.index, **{"Content-Type": b.registry.INDEX})
    for pin, raw, media in [
        (case.children[0], case.objects[case.children[0][7:]], b.registry.MANIFEST),
        (case.children[1], case.objects[case.children[1][7:]], b.registry.INDEX),
        (case.children[1], b"bad", b.registry.MANIFEST),
    ]:
        with pytest.raises(Hold, match="Unapproved"):
            target.put_manifest(pin, raw, media)
    assert not case.writes


@pytest.mark.parametrize("status", [200, 302, 404, 429, 500])
def test_require_explicit_denial_of_anonymous_access(case, status):
    case.select("version", "apply")
    case.anonymous = status
    with pytest.raises(Hold, match="Anonymous"):
        case.execute()
    assert not case.writes and not case.grants


@pytest.mark.parametrize("operation", ["inspect", "version", "latest"])
def test_missing_package_or_stale_owner_attestation_never_creates_one(case, operation):
    case.linked = False
    case.select(operation)
    with pytest.raises(Hold):
        case.execute()
    case.select("version", "apply")
    with pytest.raises(Hold):
        case.execute()
    case.linked = True
    case.env["OWNER_REVIEW"] = "absent-exclusive"
    with pytest.raises(Hold):
        case.execute()
    assert not case.grants and not case.writes


@pytest.mark.parametrize(
    "fault",
    [
        "id",
        "version",
        "incomplete",
        "extra",
        "duplicate",
        "other",
        "index",
        "tagged",
        "gap",
        "unreported",
        "pages",
        "forbidden",
        "second",
        "active",
        "foreign",
    ],
)
def test_require_original_package_and_complete_agreeing_inventory(case, fault):
    case.select("version", "apply")
    if fault == "id":
        case.package["id"] += 1
    if fault == "version":
        case.edit_versions = lambda rows: [dict(rows[0], id=11)]
    if fault == "incomplete":
        case.edit_versions = lambda rows: []
    if fault == "extra":
        case.edit_versions = lambda rows: rows + [dict(rows[0], id=12, name="other")]
    if fault == "duplicate":
        case.edit_versions = lambda rows: rows + rows
    if fault == "other":
        case.edit_versions = lambda rows: [dict(rows[0], name=case.children[1])]
    if fault == "index":
        case.stored[b.PIN[7:]] = case.index
    if fault == "tagged":
        case.edit_versions = lambda rows: [
            dict(
                rows[0],
                metadata={"package_type": "container", "container": {"tags": [b.TAG]}},
            )
        ]
    if fault in ("gap", "unreported"):
        key = case.children[2 if fault == "gap" else 1][7:]
        case.stored[key] = case.objects[key]
        if fault == "unreported":
            case.edit_versions = lambda rows: rows[-1:]
    if fault == "pages":
        case.version_headers["Link"] = "more"
    if fault == "forbidden":
        case.version_status = 403
    if fault == "second":
        case.edit_versions = lambda rows: [dict(rows[0], name=case.children[1])] + rows
    if fault == "active":
        case.live["/actions/workflows/aio-base.yml"]["state"] = "active"
    if fault == "foreign":
        case.package["repository"]["full_name"] = "other"
    with pytest.raises(Hold):
        case.execute()
    assert not case.writes


@pytest.mark.parametrize(
    "report",
    [
        {"name": b.NAME},
        {"name": "other", "tags": []},
        {"name": b.NAME, "tags": False},
        {"name": b.NAME, "tags": [b.TAG, b.TAG]},
        {"name": b.NAME, "tags": ["latest"]},
        {"name": b.NAME, "tags": ["outside"]},
        {"name": b.NAME, "tags": [b.TAG]},
    ],
)
def test_partial_requires_explicit_and_complete_tag_inventory(case, report):
    case.tag_report = report
    case.select("version")
    with pytest.raises(Hold):
        case.execute()
    assert not case.writes and not case.outputs.exists()


def test_empty_tag_array_and_null_are_allowed_only_with_anchored_versions(case):
    case.tag_report = {"name": b.NAME, "tags": []}
    assert "partial" in case.execute()
    case.registry_headers["Link"] = "more"
    with pytest.raises(Hold):
        case.execute()
    assert not case.writes


def test_recovery_progress_never_logs_session_or_body(case, capsys):
    case.select("version", "apply")
    case.lost = b.TAG
    with pytest.raises(Hold):
        case.execute()
    output = capsys.readouterr().out
    assert "package versions HTTP 200" in output
    assert "upload" not in output
    assert "write manifest" in output
    for private in ("session", "digest=", "Bearer", "Basic", "sha256:", "uploads/"):
        assert private not in output


@pytest.mark.parametrize("allowed", [True, False])
def test_cli_reports_only_known_hold_categories(monkeypatch, capsys, allowed):
    def fail(*args):
        raise Hold("Original package identity changed" if allowed else "secret URL")

    monkeypatch.setattr(b, "enroll", fail)
    monkeypatch.setenv("GH_TOKEN", "secret token")
    monkeypatch.setattr("sys.argv", ["base_enrollment", "bundle"])
    with pytest.raises(SystemExit, match="Enrollment held"):
        b.main()
    output = capsys.readouterr()
    assert ("package identity mismatch" in output.out) is allowed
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
    case.linked = False
    case.missing = status, data
    for op, stage in (("inspect", "preflight"), ("version", "apply")):
        case.select(op, stage)
        with pytest.raises(Hold):
            case.execute()
    assert not case.writes and not case.grants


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
    assert len(case.writes) == 4
