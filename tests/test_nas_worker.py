"""The collector, uploader and read-only verifier run with disjoint inputs."""

import base64
import json
import os
import re
import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import yaml
from test_nas_archive import HEAD, NOW, SHA, Local, claim, example
from test_release_setup import config

from aio_fleet import hosted_receipts, nas_release, release_build
from aio_fleet import nas_worker as worker
from aio_fleet.evidence_store import _canonical
from aio_fleet.promotion import Hold


def ledger(repo):
    chain = worker.custody.chain
    root = chain.github(worker.custody.REPOSITORY)
    ref = root + "/git/ref/heads/factory-release-" + repo.name
    payload = _canonical({"schema": 1, "repo": repo.github_repo, "active": None})
    blob = chain.blob_id(payload)
    tree = "5" * 40
    entry = {"path": "release.json", "type": "blob", "mode": "100644", "sha": blob}
    rows = {
        ref: {"object": {"type": "commit", "sha": HEAD}},
        root + "/git/commits/" + HEAD: {"sha": HEAD, "tree": {"sha": tree}},
        root + "/git/trees/" + tree: {"sha": tree, "truncated": False, "tree": [entry]},
        root + "/git/blobs/" + blob: {
            "sha": blob,
            "size": len(payload),
            "encoding": "base64",
            "content": base64.b64encode(payload).decode(),
        },
    }
    return ref, rows


@pytest.mark.parametrize(
    "case", ["ok", "tree", "ref", "blob", "truncated", "mode", "changed"]
)
def test_repository_ledger_readback(case):
    repo = SimpleNamespace(name="gbrain-aio", github_repo="wgross19/gbrain-aio")
    ref, rows = ledger(repo)
    _, _, tree, blob = rows.values()
    calls = []

    def read(address):
        calls.append(address)
        if case == "changed" and calls.count(ref) > 1:
            return {"object": {"type": "commit", "sha": "c" * 40}}
        return rows[address]

    if case == "tree":
        tree["tree"].append({**tree["tree"][0], "path": "other"})
    elif case == "mode":
        tree["tree"][0]["mode"] = "120000"
    elif case == "ref":
        rows[ref]["object"]["type"] = "tag"
    elif case == "truncated":
        tree["truncated"] = True
    elif case == "blob":
        blob["content"] = base64.b64encode(b" " * blob["size"]).decode()
    if case == "ok":
        result = worker.custody.Snapshot(repo, HEAD, read)
        assert result.data["repo"] == repo.github_repo
        assert calls[0] == calls[-1] == ref
        assert len(calls) == 5
    else:
        with pytest.raises((Hold, ValueError)):
            worker.custody.Snapshot(repo, HEAD, read)


@pytest.mark.parametrize(
    "hazard", ["second", "runner", "cloud", "link", "mode", "token", "none"]
)
def test_reader_credential_never_falls_back_or_survives(tmp_path, monkeypatch, hazard):
    path = tmp_path / "actions-read"
    value = "disposable-reader-example"
    path.write_text(value + "\n")
    path.chmod(0o400)
    monkeypatch.setattr(worker, "CREDENTIALS", tmp_path)
    with patch.dict(os.environ, {}, clear=True):
        if hazard == "second":
            (tmp_path / "worker").touch()
        elif hazard == "runner":
            os.environ["GITHUB_ACTIONS"] = "true"
        elif hazard == "cloud":
            os.environ["AWS_PROFILE"] = "dev"
        elif hazard == "link":
            path.rename(tmp_path.parent / (tmp_path.name + "-other"))
            path.symlink_to(tmp_path.parent / (tmp_path.name + "-other"))
        elif hazard == "mode":
            path.chmod(0o644)
        elif hazard == "token":
            os.environ["APP_TOKEN"] = "forbidden"
        if hazard == "none":
            with pytest.raises(RuntimeError, match="interrupted"), worker.actions():
                assert worker.github_token() == value
                raise RuntimeError("interrupted")
        else:
            with pytest.raises((Hold, OSError)), worker.actions():
                pytest.fail("uncontrolled credential")
        assert "GH_TOKEN" not in os.environ
        assert worker.github_token.cache_info().currsize == 0


def test_only_verified_envelope_enters_staging(tmp_path, monkeypatch):
    store, repo, key, pin, first, second, sign, source = example(tmp_path, monkeypatch)
    req = {
        "app": repo.name,
        "reservation": key,
        "ledger": HEAD,
        "fleet": SHA,
        "build": 42,
        "attestor": first,
        "recovery": second,
    }
    settings = config()
    settings["attestor"] = first
    settings["archive"].update(
        kind=worker.nas.ORIGIN, recovery_key=second, policy=worker.nas.FINGERPRINT
    )
    # Keep only the non-code inputs available in the read-only worker image.
    image = tmp_path / "worker-image"
    fixtures = image / "tests/fixtures"
    fixtures.mkdir(parents=True)
    shutil.copyfile("fleet.yml", image / "fleet.yml")
    shutil.copyfile(
        "tests/fixtures/catalog-history.yml", fixtures / "catalog-history.yml"
    )
    origin = {k: v for k, v in source.items() if k != "state"}
    initial = {k: v for k, v in origin.items() if k != "base"}
    settings["channels"][repo.name]["activation"] = worker.transaction(initial)
    (image / "production.json").write_bytes(_canonical(settings))
    monkeypatch.chdir(image)
    active = {
        "id": key,
        "claim": claim(source),
        "origin": origin,
        "records": {"source": source},
        "image": None,
        "verified": [],
    }
    snapshot = SimpleNamespace(
        repo=repo,
        head=HEAD,
        _remote=lambda: HEAD,
        data={"active": active, "initial": initial},
    )
    monkeypatch.setattr(worker.custody, "Snapshot", lambda *_: snapshot)
    checkout = worker.custody.verify_checkout
    rows = checkout_rows(image)
    monkeypatch.setattr(
        worker.custody,
        "verify_checkout",
        lambda fleet: checkout(fleet, rows.__getitem__),
    )
    monkeypatch.setattr(release_build, "tip", lambda _: source["state"]["main_sha"])
    monkeypatch.setattr(worker.custody, "datetime", SimpleNamespace(now=lambda _: NOW))
    inventory = worker.custody.bundle._document(store, pin)
    proof = worker.custody.bundle._document(store, inventory["proof"])
    downloads = {
        f"artifacts/{p['id']}/zip": (p["digest"], p["size"])
        for p in proof["identity"]["artifacts"].values()
    }
    monkeypatch.setattr(
        hosted_receipts, "response", lambda path: store.open(*downloads[path])
    )
    oid = worker.transaction(req)
    folder = tmp_path / "creds"
    folder.mkdir()
    monkeypatch.setattr(worker, "CREDENTIALS", folder)
    monkeypatch.setattr(worker, "datetime", SimpleNamespace(now=lambda _: NOW))
    local = Local()
    calls = []
    local.close = lambda: calls.append("closed")

    def client(path, role):
        assert path == folder / role and path.exists()
        calls.append(role)
        return local

    monkeypatch.setattr(worker.nas, "local_client", client)
    with patch.dict(os.environ, {}, clear=True):
        reader = folder / "actions-read"
        reader.write_text("disposable-reader-example")
        reader.chmod(0o600)
        working = worker.EvidenceStore(tmp_path / "collected")
        with (
            patch.dict(active["records"], {"source": {**source, "base": HEAD}}),
            pytest.raises(Hold, match="bound source"),
        ):
            worker.execute("collect", repo, req, proof["attestation"], working)
        assert not any((working.root / "objects").iterdir())
        payload = worker.execute("collect", repo, req, proof["attestation"], working)
        assert payload == {"request": oid, "inventory": list(pin)}
        assert "GH_TOKEN" not in os.environ
        reader.unlink()
        (folder / "worker").touch()
        for changed in (
            {"build": 43},
            {"ledger": SHA},
            {"attestor": second},
            {"attestor": second, "recovery": first},
            {"fleet": "5" * 40},
        ):
            with pytest.raises(Hold):
                worker.execute("stage", repo, {**req, **changed}, payload, store)
        assert not calls and not local.rows
        receipt = worker.execute("stage", repo, req, payload, working)
        assert calls == ["worker", "closed"]
        request = tmp_path / "request.json"
        request.write_bytes(_canonical(req))
        index = tmp_path / "receipt.json"
        index.write_bytes(_canonical(receipt))
        clean = tmp_path / "restore"
        output = tmp_path / "for-review"
        (folder / "worker").rename(folder / "recovery")
        argv = ["recover", *map(str, (request, index, clean, output))]
        worker.run(argv)
        assert calls == ["worker", "closed", "recovery", "closed"]
        document = json.loads(output.read_bytes())
        assert output.read_bytes() == _canonical(document)
        assert (
            worker.custody.verify_response(
                sign(document, worker.custody.NAMESPACE), document, second
            )
            == document["recovery"]
        )
        signed = sign(document, worker.custody.NAMESPACE)
        response = tmp_path / "recovered.json"
        response.write_bytes(_canonical(signed))
        package = tmp_path / "public.json"
        cli = ["package", *map(str, (request, response, clean, package))]
        with pytest.raises(Hold, match="Unmount"):
            worker.run(cli)
        folder.rename(tmp_path / "unmounted")
        worker.run(cli)
        doc = json.loads(package.read_bytes())
        assert set(doc) == {"qualification", "recovery"} and doc["recovery"] == signed
        assert doc["qualification"]["document"]["index"] == document["index"]
        reviewed = nas_release.verify(repo, key, source, settings, SHA, HEAD, 123, doc)
        assert reviewed["inventory"] == list(pin)
        signed["document"]["build"] = 1234
        response.write_bytes(_canonical(signed))
        with pytest.raises(Hold):
            worker.run([*cli[:-1], str(tmp_path / "replaced")])
        with pytest.raises(Hold, match="output"):
            worker.run(argv)
        with pytest.raises(Hold, match="directory"):
            worker.run([*argv[:-1], str(tmp_path / "other")])


@pytest.mark.parametrize("data", [b"[]", b'{"a":1,"a":2}', b"x" * 48001])
def test_reject_untrusted_files(tmp_path, data):
    path = tmp_path / "request"
    path.write_bytes(data)
    with pytest.raises((Hold, ValueError)):
        worker.load(path)


def checkout_rows(directory):
    chain = worker.custody.chain
    root = chain.github(worker.custody.REPOSITORY)
    ref = root + "/git/ref/heads/main"
    files = []
    for name in ("production.json", "fleet.yml"):
        data = (directory / name).read_bytes()
        files.append(
            {"path": name, "mode": "100644", "type": "blob", "sha": chain.blob_id(data)}
        )
    tree = "7" * 40
    rows = {
        ref: {"object": {"type": "commit", "sha": SHA}},
        root + "/git/commits/" + SHA: {"sha": SHA, "tree": {"sha": tree}},
        root + "/git/trees/" + tree: {"sha": tree, "tree": files, "truncated": False},
    }
    saved = directory / "tests/fixtures/catalog-history.yml"
    for name, child in (("tests", "1" * 40), ("fixtures", "2" * 40)):
        files.append({"path": name, "mode": "040000", "type": "tree", "sha": child})
        files = []
        rows[root + "/git/trees/" + child] = {
            "sha": child,
            "tree": files,
            "truncated": False,
        }
    files.append(
        {
            "path": saved.name,
            "mode": "100644",
            "type": "blob",
            "sha": chain.blob_id(saved.read_bytes()),
        }
    )
    return rows


def test_collect_binds_public_inputs_to_exact_main(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    paths = [
        Path("production.json"),
        Path("fleet.yml"),
        Path("tests/fixtures/catalog-history.yml"),
    ]
    paths[-1].parent.mkdir(parents=True)
    for path in paths:
        path.write_text("test-" + path.name)
    rows = checkout_rows(tmp_path)
    worker.custody.verify_checkout(SHA, rows.__getitem__)
    with pytest.raises(Hold):
        worker.custody.verify_checkout(HEAD, rows.__getitem__)
    for path in paths:
        saved = path.read_bytes()
        path.write_bytes(b"changed")
        with pytest.raises(Hold):
            worker.custody.verify_checkout(SHA, rows.__getitem__)
        path.write_bytes(saved)
    (tmp_path / "production.json").rename(tmp_path / "wrong-path")
    (tmp_path / "production.json").symlink_to(tmp_path / "wrong-path")
    with pytest.raises(Hold):
        worker.custody.verify_checkout(SHA, rows.__getitem__)


def test_offline_worker_image_and_read_only_ci():
    root = Path("infra/unraid")
    docker = (root / "Worker.Dockerfile").read_text()
    assert re.search(r"(?m)^FROM python:3\.13-trixie@sha256:[a-f0-9]{64}$", docker)
    assert "--require-hashes --no-deps --only-binary=:all:" in docker
    assert (
        "USER 1000:1000" in docker and "ADD " not in docker and "EXPOSE" not in docker
    )
    assert "useradd --uid 1000 --gid archive --no-create-home" in docker
    assert "--shell /usr/sbin/nologin archive" in docker
    assert "tests/fixtures/catalog-history.yml" in docker
    assert "COPY . " not in docker
    assert (root / "Worker.Dockerfile.dockerignore").read_text().startswith("**\n")
    packages = (root / "requirements-linux.txt").read_text().splitlines()
    assert all(
        re.fullmatch(r"[\w-]+==[0-9.]+ --hash=sha256:[a-f0-9]{64}", r) for r in packages
    )
    assert {r.split("==")[0] for r in packages} == {
        "botocore",
        "jmespath",
        "python-dateutil",
        "tzdata",
        "urllib3",
        "defusedxml",
        "PyYAML",
    }
    assert worker.nas.FINGERPRINT in Path("docs/unraid-archive.md").read_text()
    job = yaml.safe_load(Path(".github/workflows/ci.yml").read_text())["jobs"][
        "recovery"
    ]
    step = next(s for s in job["steps"] if "Worker.Dockerfile" in s.get("run", ""))
    command = step["run"]
    assert (
        "--network none" in command
        and "--read-only" in command
        and "--cap-drop ALL" in command
    )
    assert (
        "archive-worker:test selftest" in command
        and "secrets." not in str(step)
        and "environment" not in job
    )
