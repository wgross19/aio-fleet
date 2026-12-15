from pathlib import Path

import pytest

from aio_fleet import source_preview as p

FLEET = p.load_manifest(Path(__file__).parents[1] / "fleet.yml")


def case(name):
    repo = FLEET.repo(name)
    key, pin = p.PINS[name]
    upstream = next(
        c["repo"] for c in repo.raw["upstream_monitor"] if c.get("version_key") == key
    )
    plan = {
        "app": name,
        "upstream": upstream,
        "window_end": "2026-12-15",
        "candidate": {
            "tag": "v1.2.3",
            "upstream_sha": "b" * 40,
            "tarball_sha256": "b" * 64,
            "slot": f"{name}/stable/2026-12-15",
        },
    }
    original = f"ARG {key}=v1.2.2\n# keep\nARG {pin}={'a' * (64 if 'TARBALL' in pin else 40)}\n".encode()
    return repo, {"id": p.transaction(plan), "plan": plan}, original


@pytest.mark.parametrize("name", p.PINS)
def test_exact_source_pair(name):
    repo, entry, original = case(name)
    result = p.update(repo, entry, original)
    assert result == original.replace(b"v1.2.2", b"v1.2.3").replace(b"a", b"b")
    assert p.update(repo, entry, result) == result
    base = "c" * 40
    assert p.verify(repo, entry, base, base, original, {"Dockerfile": result})
    for other in [
        {"Dockerfile": result, "extra": b""},
        {"Dockerfile": result + b"RUN true\n"},
        {},
    ]:
        with pytest.raises(ValueError):
            p.verify(repo, entry, base, base, original, other)
    with pytest.raises(ValueError, match="moved"):
        p.verify(repo, entry, base, "d" * 40, original, {"Dockerfile": result})


@pytest.mark.parametrize("name", p.PINS)
def test_drift_rejected(name):
    repo, entry, original = case(name)
    for invalid in [
        original + original.lower(),
        original.replace(b"v1.2.2", b"v1.2.4"),
        original.replace(b"v1.2.2", b"v1.2.3"),
        original.replace(b"a", b"b"),
    ]:
        with pytest.raises(ValueError):
            p.update(repo, entry, invalid)
    entry["plan"]["candidate"]["tag"] = "v1.2.4"
    with pytest.raises(ValueError):
        p.update(repo, entry, original)
