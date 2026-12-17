"""Use the same transfer code on two loopback registries without registry secrets."""

import io
import json
import os
import subprocess
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from test_release_owner import AUTH, remote
from test_sealed_transfer import APP, prepare

from aio_fleet import registry_transport as rt
from aio_fleet import sealed_transfer as st
from aio_fleet.promotion import Hold, immutable_tags
from aio_fleet.release_owner import own


class Response(io.BytesIO):
    def __init__(self, status=200, body=b"", **headers):
        super().__init__(body)
        self.status = status
        self.headers = headers

    def getheader(self, k):
        return self.headers.get(k)


def mock(monkeypatch, *responses):
    calls = []
    pending = iter(responses)

    @contextmanager
    def send(*args):
        calls.append(args)
        yield next(pending)

    monkeypatch.setattr(rt, "_response", send)
    return calls


def endpoint():
    return rt.Endpoint(rt.LOCAL[0], "factory/approved", None, lambda: True)


SESSION = "7894b684-6e1f-4a8a-abb1-9d28178bceaf"
GHCR = "https://ghcr.io"
BASE = "/v2/wgross19/aio-base/blobs/"


@pytest.mark.parametrize("origin", ["", GHCR])
@pytest.mark.parametrize("repo", ["aio-base", "honcho-aio"])
@pytest.mark.parametrize(
    "session", [SESSION, "1." + SESSION, "13." + SESSION, "a_b.c-d.~x"]
)
def test_ghcr_preserves_singular_session_and_query(origin, repo, session):
    root = f"/v2/wgross19/{repo}/blobs/"
    target = root + "upload/" + session + "?state=a%2Bb&part=1"
    key = rt.digest(b"checked")
    assert rt._upload_url(GHCR, root + "uploads/", origin + target, key) == (
        target + "&digest=" + key
    )


@pytest.mark.parametrize(
    "location",
    [
        "https://other.invalid" + BASE + "upload/" + SESSION,
        "https://user@ghcr.io" + BASE + "upload/" + SESSION,
        "/v2/wgross19/other/blobs/upload/" + SESSION,
        BASE + "upload/invalid",
        BASE + "upload/.",
        BASE + "upload/..",
        BASE + "upload/1.",
        BASE + "upload/." + SESSION,
        BASE + "upload/1.." + SESSION,
        BASE + "upload/1." + SESSION + "/extra",
        BASE + "upload/1." + SESSION + "%2fextra",
        BASE + "upload/13." + SESSION + "?%64igest=wrong",
        BASE + "upload/13." + SESSION + "\\extra",
        BASE + "upload/13." + SESSION + "#other",
        BASE + "upload/13." + SESSION + "\x7f",
        BASE + "upload/13." + SESSION + ";extra",
        "/v2/wgross19/other/blobs/upload/13." + SESSION,
        "https://other.invalid" + BASE + "upload/13." + SESSION,
        BASE + "upload/" + SESSION + "/extra",
        BASE + "upload/" + SESSION + "#fragment",
        BASE + "upload/" + SESSION + "?state=x&%44igest=bad",
        BASE + "upload/" + SESSION + "%2fextra",
        BASE + "uploads/../upload/" + SESSION,
        "//ghcr.io" + BASE + "upload/" + SESSION,
    ],
)
def test_ghcr_session_cannot_redirect_or_select_digest(location):
    with pytest.raises(Hold):
        rt._upload_url(GHCR, BASE + "uploads/", location, rt.digest(b"checked"))


@pytest.mark.parametrize(
    "origin", ["https://registry-1.docker.io", "http://127.0.0.1:5111"]
)
@pytest.mark.parametrize(
    "session", ["upload/" + SESSION, "upload/1." + SESSION, "uploads/13." + SESSION]
)
def test_ghcr_session_formats_are_ghcr_only(origin, session):
    with pytest.raises(Hold):
        rt._upload_url(origin, BASE + "uploads/", BASE + session, rt.digest(b"x"))


@pytest.mark.parametrize("kind", ["upload", "uploads"])
def test_ghcr_blob_uses_exact_dotted_session(tmp_path, monkeypatch, kind):
    data = b"fixture"
    key = rt.digest(data)
    blob = tmp_path / key[7:]
    blob.write_bytes(data)
    grants = SimpleNamespace(app=APP, token=lambda host: "synthetic")
    target = rt.Endpoint("ghcr.io", "wgross19/" + APP, grants, lambda: True)
    location = target.prefix + "blobs/" + kind + "/13." + SESSION + "?state=x%2By"
    calls = mock(
        monkeypatch, Response(404), Response(202, Location=location), Response(201)
    )
    target.put_blob(blob)
    assert [(host, method, path) for host, method, path, *_ in calls] == [
        ("ghcr.io", "HEAD", target.prefix + "blobs/" + key),
        ("ghcr.io", "POST", target.prefix + "blobs/uploads/"),
        ("ghcr.io", "PUT", location + "&digest=" + key),
    ]


@pytest.mark.parametrize(
    "url",
    [
        "",
        None,
        "https://other.invalid/v2/factory/approved/blobs/uploads/id",
        "/other",
        "/v2/factory/approved/blobs/uploads/../other",
        "/v2/factory/approved/blobs/uploads/id?%64igest=wrong",
        "/v2/factory/approved/blobs/uploads/id#fragment",
        "/v2/factory/approved/blobs/uploads/id\n",
    ],
)
def test_session_restrictions(url):
    e = endpoint()
    with pytest.raises(Hold):
        rt._upload_url(e.origin, e.prefix + "blobs/uploads/", url, "sha256:" + "0" * 64)


@pytest.mark.parametrize(
    "bad",
    [
        Response(403),
        Response(401),
        Response(404, b'{"errors":[{"code":"DENIED"}]}'),
        Response(500),
        Response(200, b"bad", **{"Docker-Content-Digest": "wrong"}),
    ],
)
def test_an_error_is_not_a_missing_tag(monkeypatch, bad):
    mock(monkeypatch, bad)
    with pytest.raises(Hold):
        endpoint().read("latest")


def test_manifest_unknown(monkeypatch):
    mock(monkeypatch, Response(404, b'{"errors":[{"code":"MANIFEST_UNKNOWN"}]}'))
    assert endpoint().read("v1") is None


def test_check_upload_grants(monkeypatch):
    t = rt.Grants(APP, "dub19", "test-pat", "wgross19", "test-installation")
    calls = mock(
        monkeypatch, Response(200, b'{"token":"session"}'), Response(200, b"data")
    )
    e = rt.Endpoint("ghcr.io", "wgross19/" + APP, t, lambda: True)
    assert e.read("latest") == b"data"
    assert len(calls) == 2
    assert calls[0][0] == "ghcr.io" and calls[0][2].endswith(
        "repository%3Awgross19%2Ffastcrw-aio%3Apull%2Cpush"
    )
    assert calls[0][3]["Authorization"].startswith("Basic ")
    assert calls[1][3]["Authorization"] == "Bearer session"
    with pytest.raises(Hold):
        t.token("example.invalid")
    with pytest.raises(Hold):
        rt.Endpoint(rt.LOCAL[0], "factory/approved", t, lambda: True)
    with pytest.raises(Hold):
        rt.Endpoint("ghcr.io", "wgross19/honcho-aio", t, lambda: True)


def test_cdns_never_receive_credentials(tmp_path, monkeypatch):
    blob = tmp_path / rt.digest(b"data")[7:]
    blob.write_bytes(b"data")
    t = rt.Grants(APP, "dub19", "test-pat", "wgross19", "test-installation")
    e = rt.Endpoint("ghcr.io", "wgross19/" + APP, t, lambda: True)
    calls = mock(
        monkeypatch,
        Response(200, b'{"token":"session"}'),
        Response(
            307, Location="https://pkg-containers.githubusercontent.com/ghcr/a?sig=x"
        ),
        Response(200, b"data"),
    )
    e.verify_blob(blob)
    assert calls[-1] == (
        "pkg-containers.githubusercontent.com",
        "GET",
        "/ghcr/a?sig=x",
        {},
    )
    for url in (
        "http://pkg-containers.githubusercontent.com/a",
        "https://example.invalid/a",
        "https://pkg-containers.githubusercontent.com@other.invalid/a",
        "https://session:secret@unknown.invalid/path?sig=secret",
        "https://unknown.invalid/path?sig=secret",
    ):
        mock(monkeypatch, Response(307, Location=url))
        with pytest.raises(Hold) as exc:
            e.verify_blob(blob)
        assert "secret" not in str(exc.value) and "/path" not in str(exc.value)
    for data in (b"", b"evil", b"extra"):
        mock(monkeypatch, Response(200, data))
        with pytest.raises(Hold):
            e.verify_blob(blob)


def test_docker_origin_scoped_to_exact_host_and_registry(monkeypatch):
    name = "docker-images-prod.s3.dualstack.us-east-1.amazonaws.com"
    auth = SimpleNamespace(app=APP, token=lambda host: "grant")
    docker = rt.Endpoint(rt.HOSTS[0], "dub19/" + APP, auth, lambda: False)
    github = rt.Endpoint(rt.HOSTS[1], "wgross19/" + APP, auth, lambda: False)
    pin = rt.digest(b"blob")
    redirect = Response(307, Location="https://" + name + "/public/path?sig=signed")
    calls = mock(monkeypatch, redirect, Response(200, b"blob"))
    docker.verify_object(pin, 4)
    assert calls[0][3] == {"Authorization": "Bearer grant"}
    assert calls[1] == (name, "GET", "/public/path?sig=signed", {})
    for reader, host in (
        (github, name),
        (docker, name + ".external.invalid"),
        (docker, name + ":443"),
        (docker, name.replace("prod", "other")),
        (docker, name.replace("east", "west")),
    ):
        calls = mock(
            monkeypatch, Response(307, Location="https://" + host + "/p?sig=signed")
        )
        with pytest.raises(Hold, match="Untrusted") as exc:
            reader.verify_object(pin, 4)
        assert len(calls) == 1 and "signed" not in str(exc.value)
    for response in (
        Response(307, Location="https://example.invalid"),
        Response(200, b"evil"),
    ):
        calls = mock(monkeypatch, redirect, response)
        with pytest.raises(Hold):
            docker.verify_object(pin, 4)
        assert len(calls) == 2


def test_explicit_authority_before_manifest(monkeypatch):
    e = endpoint()
    e.guard = lambda: False
    mock(monkeypatch)
    with pytest.raises(Hold):
        e.put_manifest("latest", b"x", rt.INDEX)


def test_client_scope_guards(tmp_path, monkeypatch):
    args, _, _ = prepare(tmp_path, monkeypatch)
    for extra in ({"rehearsal": False}, {"grants": object()}):
        with pytest.raises(Hold):
            st.distribute(**args, **extra)


def test_last_second_drift(monkeypatch, tmp_path):
    args, _, new = prepare(tmp_path, monkeypatch)
    with args["store"].open(*args["pin"]) as f:
        state = json.load(f)["qualification"]
    targets = [
        st.Target(name, h + "/factory/approved", rt.digest(b"old"))
        for name, h in zip(["dockerhub", "ghcr"], rt.LOCAL, strict=True)
    ]
    with st.recover(*new) as (path, raw, _):
        client = rt.Transport(path, raw, targets, state, lambda: True)
        client.checked = set(client.endpoints)
        mock(monkeypatch, Response(200, b"changed"))
        with pytest.raises(Hold, match="moved"):
            client.copy(client.source, targets[0].repository + ":latest")


if os.getenv("AIO_LOOPBACK_REGISTRIES") == "1":

    def test_exact_production_protocol_after_lost_ack(tmp_path, monkeypatch):
        args, old, new = prepare(tmp_path, monkeypatch)
        with args["store"].open(*args["pin"]) as f:
            doc = json.load(f)
        key = doc["reservation"]
        repo = args["repo"]
        names = [host + "/factory/approved" for host in rt.LOCAL]
        with st.recover(*old) as (layout, raw, _):
            for target in names:
                subprocess.run(
                    [
                        "skopeo",
                        "copy",
                        "--all",
                        "--preserve-digests",
                        "--dest-tls-verify=false",
                        "oci:" + str(layout) + ":sealed",
                        "docker://" + target + ":latest",
                    ],
                    check=True,
                )
        put = rt.Endpoint.put_manifest
        moves = []

        def interrupt(self, tag, body, media):
            put(self, tag, body, media)
            if media == rt.INDEX:
                moves.append((self.host, tag))
                if len(moves) == 7:
                    raise TimeoutError

        monkeypatch.setattr(rt.Endpoint, "put_manifest", interrupt)
        ledger = st.Ledger(repo)
        with pytest.raises(TimeoutError), own(ledger, **AUTH) as owner:
            owner.bind(key, "source", {"checked": doc["qualification"]["main_sha"]})
            owner.bind(key, "build", {"run": doc["build_run"]})
            owner.bind(key, "evidence", {"envelope": list(args["pin"])})
            st.distribute(**args, owner=owner)
        assert st.Skopeo(True).read(names[1] + ":latest") == raw
        recovered = st.Ledger(repo)
        assert len(recovered.data["active"]["verified"]) == 6
        with own(
            recovered,
            **{
                **AUTH,
                "run": 99,
                "recover": recovered.head,
                "read_run": lambda *_: remote(),
            },
        ) as owner:
            for _ in range(2):
                assert st.distribute(**args, owner=owner) == dict.fromkeys(
                    ("dockerhub", "ghcr"), new[-1]
                )
        tags = (*immutable_tags(doc["qualification"]), "latest")
        assert moves == [(host, tag) for tag in tags for host in rt.LOCAL]
        for host in names:
            for tag in tags:
                assert rt.digest(st.Skopeo(True).read(host + ":" + tag)) == new[4]
        final = st.Ledger(repo).data
        assert final["writer"] is None and len(final["active"]["verified"]) == 8


def test_check_authority_after_opening_blob_session(tmp_path, monkeypatch):
    blob = tmp_path / rt.digest(b"data")[7:]
    blob.write_bytes(b"data")
    e = endpoint()
    calls = mock(
        monkeypatch,
        Response(404),
        Response(202, Location=e.prefix + "blobs/uploads/id"),
    )
    e.guard = lambda: len(calls) < 2
    with pytest.raises(Hold, match="authority"):
        e.put_blob(blob)
    assert [call[1] for call in calls] == ["HEAD", "POST"]


def test_identity_and_grant_rechecked_after_rotation(monkeypatch):
    clock = 0
    requests = []
    credentials = rt.Grants(APP, "dub19", "fixture", "wgross19", "example")

    def identity(user, secret):
        assert (user, secret) == ("dub19", "fixture")
        return "owner"

    def repo(user, app, bearer, *, private):
        assert (user, app, bearer, private) == ("dub19", APP, "owner", False)
        requests.append("repo")
        if clock > 0:
            raise ValueError("sensitive metadata")

    value = rt.base64.urlsafe_b64encode(b'{"exp":1300}').decode().rstrip("=")
    grant = "header." + value + ".signature"
    monkeypatch.setattr(rt, "verified_owner", identity)
    monkeypatch.setattr(rt, "require_repo", repo)
    monkeypatch.setattr(rt, "scoped_token", lambda *args: grant)
    monkeypatch.setattr(rt.time, "monotonic", lambda: clock)
    monkeypatch.setattr(rt.time, "time", lambda: 1000 + clock)
    assert credentials.token(rt.HOSTS[0]) == credentials.token(rt.HOSTS[0]) == grant
    clock = 121
    with pytest.raises(Hold, match="identity") as exc:
        credentials.token(rt.HOSTS[0])
    assert "sensitive" not in str(exc.value) and requests == ["repo", "repo"]
    with pytest.raises(Hold):
        rt.Grants(APP, "dub19", "fixture", "other", "example")
