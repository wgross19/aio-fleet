"""Offline tests against the effective Unraid fields, without user data."""

from pathlib import Path
from xml.etree.ElementTree import Element, SubElement  # nosec B405

import pytest
import yaml
from defusedxml import ElementTree as ET

from aio_fleet.manifest import load_manifest
from aio_fleet.saved_template import interface, saved_template_failures

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = load_manifest(ROOT / "fleet.yml")
HISTORY = yaml.safe_load((ROOT / "tests/fixtures/catalog-history.yml").read_text())


def historical_xml(app, group):
    base = HISTORY[app]["reference"]
    delta = group["delta"]
    fields = {
        key: (set(values) - set(delta["absent"].get(key, ())))
        | set(delta["legacy"].get(key, ()))
        for key, values in base.items()
    }
    root = Element("Container", version="2")
    SubElement(root, "Repository").text = MANIFEST.repo(app).image_name
    for key, kind in (("variables", "Variable"), ("ports", "Port"), ("paths", "Path")):
        for item in sorted(fields[key]):
            target, _, mode = item.partition(":")
            SubElement(
                root,
                "Config",
                Type=kind,
                Target=target,
                Mode=mode,
                Required=str(f"{kind}:{target}" in fields["required"]).lower(),
                Mask=str(target in fields["masked"]).lower(),
            )
    assert interface(root) == fields
    return root


@pytest.mark.parametrize(
    "app,count", [("gbrain-aio", 12), ("fastcrw-aio", 5), ("honcho-aio", 6)]
)
def test_catalog_history(app, count):
    groups = HISTORY[app]["history"]
    assert len({ref for group in groups for ref in group["revisions"]}) == count
    for group in groups:
        root = historical_xml(app, group)
        issues = saved_template_failures(MANIFEST.repo(app), "example.xml", root)
        # The reference is the newest template. Earlier surfaces with removed
        # fields or extra required inputs are migration cases, not suitable replacements for it.
        assert bool(issues) == bool(
            group["delta"]["absent"] or group["delta"]["legacy"].get("required")
        )
    assert "saved_template" in MANIFEST.repo(app).raw


def test_intermediate_gbrain_layout():
    group = next(
        g
        for g in HISTORY["gbrain-aio"]["history"]
        if any(s.startswith("755a00ac") for s in g["revisions"])
    )
    fields = interface(historical_xml("gbrain-aio", group))
    assert fields["paths"] == {"/data/aio:rw", "/my-brain:rw"}
    assert "AIO_APPDATA" not in fields["variables"]


def test_v2_ignores_legacy_paths_and_ports():
    root = ET.fromstring("""<Container version="2">
        <Data><Volume><ContainerDir>/data</ContainerDir></Volume></Data>
        <Networking><Publish><Port><ContainerPort>3000</ContainerPort></Port></Publish></Networking>
        </Container>""")
    assert not interface(root)["paths"]
    assert not interface(root)["ports"]
    root.set("version", "1")
    assert interface(root)["paths"] == {"/data:rw"}
    assert interface(root)["ports"] == {"3000:tcp"}


@pytest.mark.parametrize(
    "target,attribute,value,expected",
    [
        ("POSTGRES_PASSWORD", "Mask", "false", "lost masked"),
        ("/session-logs", "Mode", "rw", "lost paths"),
        ("3132", "Mode", "udp", "lost ports"),
        ("GBRAIN_LAN_BIND", "Target", "LAN_BIND", "lost variables"),
        ("AIO_APPDATA", "Required", "true", "newly required"),
    ],
)
def test_regressions(target, attribute, value, expected):
    repo = MANIFEST.repo("gbrain-aio")
    root = historical_xml(repo.name, HISTORY[repo.name]["history"][-1])
    root.find(f"Config[@Target='{target}']").set(attribute, value)
    assert expected in " ".join(saved_template_failures(repo, "app.xml", root))


def test_additive_changes_allowed_channel_move_blocked():
    repo = MANIFEST.repo("honcho-aio")
    root = historical_xml(repo.name, HISTORY[repo.name]["history"][-1])
    SubElement(
        root, "Config", Type="Variable", Target="BACKUP_ENABLED", Required="false"
    )
    root.find("Config[@Target='POSTGRES_PASSWORD']").set("Required", "false")
    assert saved_template_failures(repo, "app.xml", root) == []
    root.find("Repository").text = repo.image_name + ":alpha"
    assert saved_template_failures(repo, "app.xml", root)


@pytest.mark.parametrize(
    "field",
    ["CRW_SEARCH__GITHUB_ENGINES", "CRW_SEARCH__RESEARCH_ENGINES", "CRW_SERVER__PORT"],
)
def test_incompatible_optional_fastcrw_settings(field):
    repo = MANIFEST.repo("fastcrw-aio")
    root = historical_xml(repo.name, HISTORY[repo.name]["history"][-1])
    port = root.find("Config[@Type='Port']")
    port.text = "3311"
    assert saved_template_failures(repo, "catalog", root) == []
    bad = SubElement(
        root,
        "Config",
        Type="Variable",
        Target=field,
        Required="false",
        Default="sensitive-default",
    )
    bad.text = "sensitive-value"
    (issue,) = saved_template_failures(repo, "catalog", root)
    assert field in issue and "sensitive" not in issue
    assert root.find(f"Config[@Target='{field}']").text == bad.text
    root.remove(bad)
    assert saved_template_failures(repo, "catalog", root) == []
    assert port.text == "3311"


def test_old_engine_fields_require_review_even_without_required_port():
    repo = MANIFEST.repo("fastcrw-aio")
    root = historical_xml(repo.name, HISTORY[repo.name]["history"][0])
    root.find("Config[@Target='CRW_SERVER__PORT']").set("Required", "false")
    issues = saved_template_failures(repo, "old.xml", root)
    assert len(issues) == 3
    assert sum("obsolete engine field" in issue for issue in issues) == 2
    assert any("internal health port at 3000" in issue for issue in issues)
