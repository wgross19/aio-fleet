"""Exercise only the wrapper selection block with a synthetic image inspector."""

import subprocess
from pathlib import Path

import pytest

ROOT = Path("infra/dind-gbrain")
EARLIER = "5c2baaf7ede3f0cd1621b5a812ec1f043eb8bb066fd96abf3c4c98224c7291d8"
SAME_SCHEMA = "f6aa081e62f037affd1621de5f33df06360b77c8c609cb766532e299c96d0e50"


@pytest.mark.parametrize(
    "manifest,scenario,expected",
    [
        (EARLIER, "prior", "362 wrappers-362"),
        (EARLIER, "candidate", "364 wrappers"),
        (SAME_SCHEMA, "prior", f"364 wrappers-{SAME_SCHEMA}"),
        (SAME_SCHEMA, "candidate", "364 wrappers"),
        ("1" * 64, "prior", "364 wrappers"),
        (SAME_SCHEMA, "wrong-image", None),
        (SAME_SCHEMA, "link", None),
    ],
)
def test_exact_predecessor_wrapper_selection(tmp_path, manifest, scenario, expected):
    script = (ROOT / "workload/workload.sh").read_text()
    start = script.index("schema=364")
    end = script.index(
        "test \"$(docker image inspect -f '{{.Id}} {{.Architecture}}'", start
    )
    prior = f"wrappers-{SAME_SCHEMA}"
    old = (ROOT / "continuity" / prior).read_bytes()
    if scenario == "link":
        (tmp_path / prior).symlink_to("missing")
    else:
        (tmp_path / prior).write_bytes(old)
    # Nothing from the real daemon or registry is needed. Only this stub exists.
    selector = script[start:end].replace("@CONFIG@", "a" * 64)
    command = (
        """
    set -eu
    image=$1
    library=$2
    docker() {
        [[ "$1 $2" == "image inspect" && "$5" == "dub19/gbrain-aio@$library" ]] || return 1
        echo "$PREVIOUS"
    }
    """
        + selector
        + 'echo "$schema $wrapper_file"'
    )
    image = {"candidate": "a", "wrong-image": "c"}.get(scenario, "b")
    result = subprocess.run(
        [
            "/bin/bash",
            "-c",
            command,
            "selector",
            "sha256:" + image * 64,
            "sha256:" + manifest,
        ],
        cwd=tmp_path,
        check=False,
        capture_output=True,
        text=True,
        env={"PATH": "/nonexistent", "PREVIOUS": "sha256:" + "b" * 64},
    )
    if expected is None:
        assert result.returncode != 0 and not result.stdout
    else:
        assert result.returncode == 0 and result.stdout.strip() == expected
