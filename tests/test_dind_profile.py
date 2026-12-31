import json
from pathlib import Path

import pytest

from aio_fleet import dind_profile as profile
from aio_fleet import docker_manager as dm
from aio_fleet.promotion import Hold

XML = b"<Container><Changes>old</Changes><Config Mask='true'>value</Config></Container>"


def patch():
    cpu = profile.policy.CPU
    manifest = "sha256:" + "1" * 64
    return {
        "source": "b" * 40,
        "repo": profile.policy.APP,
        "version": "v0.60.894.0-aio.1",
        "identity": {"id": 941, "attempt": 1, "fleet": "a" * 40},
        "build_run": "941",
        "index": "sha256:" + "2" * 64,
        "platforms": {cpu: manifest},
        "facts": {cpu: {"subject": manifest, "config": "sha256:" + "3" * 64}},
    }


def test_ordinary_patch_only_changes_binding_and_runtime_version(monkeypatch):
    build = patch()
    tree, cases = dm.profile()
    cases["00"]["source"] = profile.digest(XML)[7:]
    monkeypatch.setattr(dm, "profile", lambda: (tree, cases))
    files = profile.material(build, XML, XML.replace(b"old", b"new"))
    assert json.loads(files["matrix.json"])["00"]["revision"] == build["source"]
    assert b'"native":"0.60.894.0","schema":364' in files["register.sh"]
    for k, v in files.items():
        if k not in {"matrix.json", "register.sh"}:
            assert v == (Path(dm.ROOT) / k).read_bytes()
    assert dm.selection(build) is None
    for key in ("source", "index", "version"):
        with pytest.raises(Hold):
            profile.material({**build, key: "bad"}, XML, XML)
    build["facts"][profile.policy.CPU]["subject"] = build["index"]
    with pytest.raises(Hold):
        profile.material(build, XML, XML)


@pytest.mark.parametrize("edit", [b"<Config/>", b"</Changes><Changes>", b""])
def test_no_markup_in_variable_slot(edit):
    with pytest.raises(Hold):
        profile.interface(XML.replace(b"old", edit))


def test_settings_are_part_of_the_profile():
    for old, new in [(b"true", b"false"), (b"value", b"other")]:
        assert profile.interface(XML) != profile.interface(XML.replace(old, new))
    with pytest.raises(Hold):
        profile.material(patch(), XML, XML)
