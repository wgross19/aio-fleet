import fnmatch
import json
import shutil
import zipfile
from pathlib import Path

import pytest
import yaml
from test_archive_audit import make_pair
from test_public_release import complete

from aio_fleet import qualified_transfer as qt


def inputs(tmp_path, app, arches, fault=None):
    root = tmp_path / "pairs"
    root.mkdir()
    for arch in arches:
        pair = make_pair(tmp_path, None if fault == "extra" else fault, app, arch)
        for name, kind in (("build", "candidate"), ("observation", "observation")):
            dest = root / f"{kind}-42-1-{app}-{arch}"
            dest.mkdir()
            with zipfile.ZipFile(pair[name]) as z:
                for member in z.namelist():
                    assert member in (*qt.BUILD, *qt.REPORT)
                    (dest / member).write_bytes(z.read(member))
    return root


@pytest.mark.parametrize(
    "app,dual",
    [(name, False) for name in qt.FIXTURES]
    + [("gbrain-aio", True), ("honcho-aio", True)],
)
def test_exact_platform_map(tmp_path, app, dual):
    repo, _ = complete(app, dual=dual)
    arches = ["amd64", "arm64"] if dual else ["amd64"]
    root = inputs(tmp_path, app, arches)

    def call(name):
        return qt.assemble(root, tmp_path / name, app, "42", "1", "f" * 40, repo=repo)

    raw, records = call("first")
    assert call("second") == (raw, records)
    desc = json.loads(raw)["manifests"]
    assert [x["digest"] for x in desc[: len(arches)]] == [
        records["linux/" + a]["subject"] for a in arches
    ]
    assert [
        x["annotations"]["vnd.docker.reference.digest"] for x in desc[len(arches) :]
    ] == [r["subject"] for r in records.values()]
    assert json.loads((tmp_path / "first/index.json").read_bytes())["manifests"][0][
        "digest"
    ] == qt.digest(raw)


@pytest.mark.parametrize(
    "fault",
    [
        "missing",
        "wrong_app",
        "extra",
        "run",
        "attempt",
        "receipt",
        "tampered",
        "checksum",
        "source",
        "link",
        "revision",
        "external",
        "unexpected",
    ],
)
def test_mismatch_before_copy(tmp_path, fault):
    app = "honcho-aio"
    root = inputs(
        tmp_path, app, ["amd64"] if fault == "missing" else ["amd64", "arm64"], fault
    )
    if fault == "unexpected":
        (root / "other").mkdir()
    if fault == "extra":
        (next(root.iterdir()) / "extra").touch()
    with pytest.raises(qt.Hold):
        qt.assemble(
            root,
            tmp_path / "layout",
            "bad" if fault == "wrong_app" else app,
            "42",
            "1",
            "a" * 40 if fault == "revision" else "f" * 40,
            repo=complete(app, dual=True)[0],
        )


@pytest.mark.parametrize(
    "fault", [None, "conflict", "lost", "corrupt", "missing", "drift"]
)
def test_retry_reads_real_files(tmp_path, monkeypatch, fault):
    app = "fastcrw-aio"
    root = inputs(tmp_path, app, ["amd64"])
    layout = tmp_path / "layout"
    raw, _ = qt.assemble(root, layout, app, "42", "1", "f" * 40)
    tags = [t + ":trial" for t in qt.TARGETS]
    remote = {tags[1]: b"other"} if fault == "conflict" else {}
    writes = []
    pulls = []

    def read(self, ref):
        assert self.rehearsal and ref in tags
        return remote.get(ref)

    def copy(src, dst, option):
        if option == "--dest-tls-verify=false":
            assert src == "oci:" + str(layout) + ":trial"
            assert dst in ["docker://" + t for t in tags]
            writes.append(dst)
            if fault != "lost":
                remote[dst[9:]] = raw
        else:
            assert option == "--src-tls-verify=false"
            assert src in ["docker://" + t + "@" + qt.digest(raw) for t in qt.TARGETS]
            pulls.append(src)
            dest = Path(dst[4:].removesuffix(":readback"))
            shutil.copytree(layout, dest, dirs_exist_ok=True)
            blob = next((dest / "blobs/sha256").iterdir())
            if fault == "corrupt":
                blob.write_bytes(b"x" * blob.stat().st_size)
            if fault == "missing":
                blob.unlink()
            if fault == "drift":
                remote[tags[0]] = b"changed"

    monkeypatch.setattr(qt.Skopeo, "read", read)
    monkeypatch.setattr(qt, "copy", copy)

    def run():
        assert qt.transfer(layout, raw, stop_after_first=True) == [0]
        assert qt.transfer(layout, raw) == [1]
        assert qt.transfer(layout, raw) == []

    if fault:
        with pytest.raises(qt.Hold):
            run()
        if fault == "conflict":
            assert not writes
    else:
        run()
        assert len(writes) == 2 and len(pulls) == 4


def test_separate_transfer_job():
    workflow = Path(".github/workflows/candidate-rehearsal.yml").read_text()
    job = yaml.safe_load(workflow)["jobs"]["transfer"]
    assert job["needs"] == "qualify" and "if" not in job
    assert set(job["strategy"]["matrix"]["app"]) == set(qt.FIXTURES)
    assert not any(
        x in str(job)
        for x in [
            "buildx",
            "docker pull",
            "repository:",
            "login-action",
            "secrets.",
            "environment:",
        ]
    )
    downloads = [
        s["with"]["pattern"]
        for s in job["steps"]
        if "download-artifact@" in s.get("uses", "")
    ]
    assert downloads == [
        "*-${{ github.run_id }}-${{ github.run_attempt }}-${{ matrix.app }}-*"
    ]
    # One matching artifact is flattened. Even a one-platform app must
    # receive the two artifacts in one invocation.
    for app in qt.FIXTURES:
        pattern = (
            downloads[0]
            .replace("${{ github.run_id }}", "42")
            .replace("${{ github.run_attempt }}", "1")
            .replace("${{ matrix.app }}", app)
        )
        all_names = [
            f"{kind}-42-1-{row['app']}-{row['arch']}"
            for row in qt.matrix()["include"]
            for kind in ("candidate", "observation")
        ]
        matches = fnmatch.filter(
            all_names + ["candidate-42-2-" + app + "-amd64", "transfer-42-1-" + app],
            pattern,
        )
        assert len(matches) == 2
        assert all("-42-1-" + app + "-" in m for m in matches)
