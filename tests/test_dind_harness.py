"""Exercise the offline kit with synthetic data and without a Docker socket."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from aio_fleet import docker_manager as dm

ROOT = dm.ROOT.resolve()


def test_profile_inventory():
    _, matrix = dm.profile()
    history = yaml.safe_load(Path("tests/fixtures/catalog-history.yml").read_bytes())[
        "gbrain-aio"
    ]["history"]
    assert sorted(r for group in history for r in group["revisions"]) == sorted(
        row["revision"] for k, row in matrix.items() if k != "00"
    )
    assert {row["layout"] for row in matrix.values()} == set(range(7))
    assert sum(v["fields"] for v in matrix.values()) == 507
    assert sum(v["masks"] for v in matrix.values()) == 133
    for file in ROOT.glob("*.sh"):
        subprocess.run(["bash", "-n", str(file)], check=True)
    for file in ROOT.glob("*.py"):
        compile(file.read_bytes(), str(file), "exec")


def test_no_host_fallback(tmp_path):
    # A daemon lookalike must not be reached outside the prepared namespace.
    fake = tmp_path / "docker"
    fake.write_text("#!/bin/sh\ntouch called\n")
    fake.chmod(0o700)
    result = subprocess.run(
        ["/bin/bash", str(ROOT / "bounds.sh")],
        cwd=tmp_path,
        env={"PATH": str(tmp_path)},
    )
    assert result.returncode == 61 and not (tmp_path / "called").exists()


def test_ordered_probe():
    transcript = """OBS start 00 fresh 100
OBS ready 00 364 4
HTTP /mcp 401
OBS source fresh
OBS OAuth 0
read disk scopes 0
OBS stale denied 0
OBS tested fresh
OBS peak 00 100
OBS latency 00 3
OBS stopped 00 fresh 112
"""
    last = (
        transcript.replace("fresh", "verify")
        .replace("OBS stale denied 0\n", "")
        .replace("100", "120")
        .replace("112", "134")
    )
    good = transcript + last + "OBS lifecycle 00\nPASS-cycle\n"
    for data in [
        good,
        good.replace("OBS stale denied 0\n", ""),
        good.replace("401", "200"),
        good.replace("364", "362"),
        good + last,
    ]:
        result = subprocess.run(
            [
                "awk",
                "-v",
                "keys=00",
                "-v",
                "phase=cycle",
                "-v",
                "legacy=0",
                "-f",
                str(ROOT / "observe.awk"),
            ],
            text=True,
            input=data,
            capture_output=True,
        )
        assert (result.returncode == 0) == (data == good)
        if result.returncode == 0:
            assert len(result.stdout.splitlines()) == 2


def test_collect(tmp_path):
    (tmp_path / "state").mkdir()
    (tmp_path / "began").write_text("0")
    (tmp_path / "engine").write_text("28.1.2")
    pin = dm.pin({})
    (tmp_path / "layers").write_text(json.dumps([pin]))
    n = 0
    for i in range(13):
        key = f"{i:02}"
        (tmp_path / f"state/{key}.trace").write_text(
            json.dumps(dict.fromkeys(dm.TRACE[:-1], pin))
        )
        rows = []
        for mode in ["write", "edit", "verify"] if i else ["fresh", "verify"]:
            n += 1
            (tmp_path / f"{key}-{mode}.id").write_text(f"{n:064x}")
            schema = (343 if i <= 4 else 362) if mode == "write" else 364
            rows.append(f"{key} {mode} {schema} {n * 10} {n * 10 + 8} 4 2 100")
        (tmp_path / f"{key}.rows").write_text("\n".join(rows))

    def run():
        return subprocess.run(
            [sys.executable, "-IB", str(ROOT / "collect.py")],
            cwd=tmp_path,
            capture_output=True,
        )

    assert run().returncode == 0
    result = tmp_path / "observations.json"
    assert len(json.loads(result.read_bytes())["cases"]) == 13
    assert "00000000000000000000" not in result.read_text()
    result.unlink()
    (tmp_path / "12-verify.id").write_text(f"{1:064x}")
    assert run().returncode != 0 and not result.exists()


@pytest.mark.parametrize(
    "bad", ["--privileged", "--net=host", "-v /:/host", "--pid=host"]
)
def test_no_argument_injection(tmp_path, bad):
    # The comparison happens before writing any argument file.
    (tmp_path / "bundle").mkdir()
    xml = '<Container version="2"><Name>@SESSION@-x00</Name><Network>none</Network><Repository>@IMAGE@</Repository><Config Target="3132" Name="" Mask="" Required="" Type="Port" Default="" Display="" Mode="tcp" Description="">43100</Config></Container>'
    (tmp_path / "bundle/00.xml").write_text(xml)
    code = """
import runpy,sys,xml.etree.ElementTree as ET,shlex
validate=runpy.run_path(sys.argv[1])["validate"]
xml=open('bundle/00.xml').read()
config=dict(ET.fromstring(xml).find('Config').attrib,Value='43100')
name="@SESSION@-x00"
cmd=['/usr/local/emhttp/plugins/dynamix.docker.manager/scripts/docker','create','--name='+name,'--net=none','--pids-limit','2048','-e','TZ=UTC','-e','HOST_OS=Unraid','-e','HOST_HOSTNAME=isolated','-e','HOST_CONTAINERNAME='+name,'-l','net.unraid.docker.managed=dockerman','-l','net.unraid.docker.webui=https://[IP]:[PORT:3132]','--hostname='+name,'@IMAGE@']
def check(words):
    validate('00','none',[xml,[shlex.join(words),name,'@IMAGE@'],[config]])
check(cmd)
try: check(cmd[:-1]+[sys.argv[2]]+cmd[-1:])
except AssertionError: pass
else: raise SystemExit(1)
"""
    subprocess.run(
        [sys.executable, "-IB", "-c", code, str(ROOT / "check.py"), bad],
        cwd=tmp_path,
        check=True,
    )


def test_session_and_secret_neutral_trace():
    code = """
import runpy,sys
trace=runpy.run_path(sys.argv[1])['normalized_trace']
def sample(char):
    session='dm'+char*16
    image='sha256:'+char*64
    secret=char*48
    trace.__globals__.update(session=session,image=image)
    timestamp="1800000001" if char=="a" else "1800000002"
    xml=f"<Container><DateInstalled>{timestamp}</DateInstalled>{session}{secret}</Container>"
    rows={"none":[xml,[session,image],[{"Target":"POSTGRES_PASSWORD","Value":secret}]]}
    d={"Mounts":[],"HostConfig":{"NetworkMode":"none","PortBindings":{},"Privileged":False},"Config":{"Env":["POSTGRES_PASSWORD="+secret],"User":"","Entrypoint":[],"Cmd":[]}}
    return trace(rows,d)
assert sample('a')==sample('b')
"""
    subprocess.run(
        [sys.executable, "-IB", "-c", code, str(ROOT / "check.py")], check=True
    )


def test_save_time_is_the_only_ignored_xml_change():
    code = """
import runpy,sys
stable=runpy.run_path(sys.argv[1])['stable_xml']
date='<DateInstalled>1800000001</DateInstalled>'
def doc(inner):
    return '<Container>'+inner+'<Config Mask="true">1800000001</Config></Container>'
xml=doc(date)
assert stable(xml)==stable(doc(date.replace('001','002')))
assert stable(xml)!=stable(xml.replace('true','false'))
assert stable(xml)!=stable(xml.replace('001</Config>', '002</Config>'))
assert stable(xml)!=stable(xml.replace('<Config', ' <Config'))
for bad in ('',date*2,'<Other>'+date+'</Other>',date.replace('1800000001',''),
            date.replace('1800000001','180000000x'),date.replace('1800000001','0180000001'),
            date.replace('1800000001','&#49;800000001'),date.replace('>1',' a="1">1'),
            date.replace('>1','><Other/>1'),'<!--'+date+'-->'+date):
    try: stable(doc(bad))
    except (AssertionError,ValueError): continue
    raise SystemExit('accepted ambiguous save time')
"""
    subprocess.run(
        [sys.executable, "-IB", "-c", code, str(ROOT / "check.py")], check=True
    )
