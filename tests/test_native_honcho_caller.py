import re
from pathlib import Path

import yaml


def test_honcho_replay_only_on_reviewed_pin_change():
    root = Path(__file__).resolve().parents[1] / ".github/workflows"
    path = root / "native-honcho.yml"
    caller = yaml.safe_load(path.read_text())
    assert caller[True] == {
        "push": {"branches": ["main"], "paths": [".github/workflows/" + path.name]}
    }
    job = caller["jobs"]["replay"]
    pins = job["with"]
    assert set(pins) == {"app_main_sha", "app_test_ref"}
    assert pins["app_main_sha"] == pins["app_test_ref"]
    assert re.fullmatch("[0-9a-f]{40}", pins["app_main_sha"])
    assert job["uses"] == "./.github/workflows/honcho-arm64-release-qualification.yml"
    assert "secrets" not in job
    worker = yaml.safe_load((root / Path(job["uses"]).name).read_text())
    for target in [worker, caller]:
        assert target["permissions"] == {"contents": "read"}
    assert set(worker[True]) == {"workflow_dispatch", "workflow_call"}
    assert set(worker[True]["workflow_call"]["inputs"]) == set(pins)
    guard = worker["jobs"]["qualify"]["if"]
    assert "github.ref == 'refs/heads/main'" in guard
    assert (
        "github.workflow_ref == 'wgross19/aio-fleet/.github/workflows/native-honcho.yml@refs/heads/main'"
        in guard
    )
    assert "inputs.app_test_ref == inputs.app_main_sha" in guard
