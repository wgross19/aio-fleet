"""Prepare a new shadow trial from reviewed public inputs, entirely offline."""

import hashlib
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

if not __debug__ or not sys.flags.isolated:
    raise SystemExit("Use python3 -IB prepare.py")

KIT = Path(__file__).resolve().parent


def checked(p, expected):
    assert p.is_file() and not p.is_symlink()
    data = p.read_bytes()
    assert hashlib.sha256(data).hexdigest() == expected, p
    return data


def digest(b):
    return hashlib.sha256(b).hexdigest()


def generate(inputs, out, session, image, daemon):
    assert re.fullmatch("dm[a-f0-9]{16}", session)
    assert re.fullmatch("sha256:[a-f0-9]{64}", image)
    assert re.fullmatch("[0-9a-f-]{36}", daemon)
    assert out.name == session and out.parent.resolve() == out.parent
    out.mkdir(mode=0o700)
    matrix = json.loads((KIT / "matrix.json").read_bytes())
    assert list(matrix) == [f"{i:02}" for i in range(13)]
    src = checked(
        inputs / "Helpers.php",
        "a6f4529e40767e574fc23a868cf343ff0f98fd5aa5432265283c328178c715c2",
    )
    api = checked(
        inputs / "CreateDocker.php",
        "2d1f0807d8b60d40fa4b3ed2c26fb4302947ca69b09d70c0f07327f90a295da0",
    )
    assert (
        api.index(b"->getUserTemplate(")
        < api.index(b"file_get_contents($tmpl)")
        < api.index(b"xmlToCommand($tmpl)")
        < api.index(b"execCommand($cmd, $echo)")
    )
    routines = src[
        src.index(b"function xml_encode(") : src.index(
            b"function connectExtraNetworks("
        )
    ]
    assert (
        digest(routines)
        == "da65b0f696ac943cbe37d052e6a48c452c3822c17d4e6bde6eb542f92da89f0c"
    )

    native = b"<?php\n" + b"".join(src.splitlines(keepends=True)[26:583])
    assert (
        digest(native)
        == "caa3419f5b416a266aa5abc851af9fa2cb77e994fbc3048ccf8fd361421ba484"
    )
    # Preserve the upstream copyright and permission notice alongside the slice.
    (out / "NOTICE").write_bytes(b"".join(src.splitlines(keepends=True)[1:12]))
    (out / "native.php").write_bytes(native)

    def render(s):
        return (
            s.replace("@SESSION@", session)
            .replace("@IMAGE@", image)
            .replace("@DAEMON@", daemon)
        )

    paths = {
        "/data/aio": "app",
        "/my-brain": "docs",
        "/source/brain": "docs",
        "/session-logs": "sessions",
        "/backups": "backup",
        "/data/postgres": "pg",
        "/config/caddy": "ca",
        "/var/lib/gbrain": "home",
    }

    for key, old in matrix.items():
        i = int(key)
        raw = checked(inputs / (key + ".xml"), old["source"])
        doc = ET.fromstring(raw)
        assert doc.attrib == {"version": "2"} and doc.findtext("Privileged") == "false"
        assert not any(
            doc.findtext(k)
            for k in ("PostArgs", "ExtraParams", "MyIP", "ExtraNetworks", "MyMAC")
        )
        fields = doc.findall("Config")
        assert len(fields) == old["fields"] == len({x.get("Target") for x in fields})
        assert sum(x.get("Mask") == "true" for x in fields) == old["masks"]
        assert doc.findtext("WebUI") == "https://[IP]:[PORT:3132]"
        root = ET.Element("Container", version="2")
        for tag, val in dict(
            Name="@SESSION@-x" + key,
            Network="none",
            Repository="@IMAGE@",
            WebUI=doc.findtext("WebUI"),
            Shell="sh",
            Privileged="false",
            ExtraParams="--hostname=@SESSION@-x" + key,
        ).items():
            ET.SubElement(root, tag).text = val
        for x in fields:
            t = x.get("Target")
            typ = x.get("Type")
            if typ == "Path":
                assert x.get("Mode") == ("ro" if t == "/session-logs" else "rw")
                x.text = "/home/@SESSION@/case" + key + "/" + paths[t]
                x.set("Default", x.text)
            elif typ == "Port":
                assert t == "3132" and x.get("Mode") == "tcp"
                x.text = str(43100 + i)
            else:
                assert typ == "Variable" and re.fullmatch("[A-Z][A-Z_0-9]*", t)
                overrides = dict(
                    GBRAIN_ADMIN_BOOTSTRAP_TOKEN="TEST_ADMIN",
                    POSTGRES_PASSWORD="TEST_POSTGRES" if i else "",
                    GBRAIN_LAN_BIND="127.0.0.1",
                    GBRAIN_PUBLIC_URL="https://127.0.0.1:3132",
                    OLLAMA_BASE_URL="http://127.0.0.1:11434/v1",
                )
                if t in overrides:
                    x.text = overrides[t]
            x.set("Description", "Synthetic " + t)
            root.append(x)
        xml = ET.tostring(root, encoding="unicode")
        assert "/mnt/" not in xml

        assert digest(xml.encode()) == old["fixture"]
        (out / (key + ".xml")).write_text(render(xml))
    for path in KIT.iterdir():
        if path.is_file() and path.name != "prepare.py":
            (out / path.name).write_text(render(path.read_text()))
    with (out / "kit.sha").open("x") as f:
        for path in sorted(out.iterdir()):
            if path.name != "kit.sha":
                print(digest(path.read_bytes()), " " + path.name, file=f)


if __name__ == "__main__":
    inputs, out, config, daemon = sys.argv[1:]
    generate(Path(inputs), Path(out), Path(out).name, config, daemon)
