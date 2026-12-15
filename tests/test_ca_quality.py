from pathlib import Path

import pytest
from defusedxml import ElementTree as ET

from aio_fleet.ca_quality import quality
from aio_fleet.manifest import load_manifest

APP = load_manifest(Path(__file__).parents[1] / "fleet.yml").repo("gbrain-aio")


def validate(field, repeat=1):
    root = ET.fromstring("<Container>" + field * repeat + "</Container>")
    return quality(APP, "source.xml", root)


SECRET = '<Config Name="Password" Target="POSTGRES_PASSWORD" Default="" Type="Variable" Description="Keep the existing database password." Mask="true" Required="false"/>'
OPTION = '<Config Name="Automatic backups" Target="AIO_BACKUP_ENABLED" Default="false|true" Type="Variable" Description="Enable only after testing a restore." Mask="false" Required="false">false</Config>'


@pytest.mark.parametrize("field", [SECRET, OPTION])
def test_optional_and_explained(field):
    assert not validate(field)
    assert validate(field, 2)


def test_unsafe_changes():
    assert validate(SECRET.replace('Mask="true"', 'Mask="false"'))
    assert validate(SECRET.replace("Keep the existing database password.", "TBD"))
    assert validate(SECRET.replace('Default=""', 'Default="planted"'))
    assert validate(OPTION.replace(">false<", ">true<"))
    assert validate(OPTION.replace('Required="false"', 'Required="true"'))
    assert validate(
        OPTION.replace("false|true", "true|false").replace(">false<", ">true<")
    )
