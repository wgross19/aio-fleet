"""Independent data-only oracle. Never pass a command string to a shell."""

import hashlib
import json
import os
import re
import shlex
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

if not __debug__ or not sys.flags.isolated:
    raise SystemExit("Use python3 -IB")
root = Path("bundle")
session = "@SESSION@"
image = "@IMAGE@"


def validate(key, net, result):
    xml, (command, name, ref), configs = result
    original = ET.parse(root / (key + ".xml")).getroot()
    saved = ET.fromstring(xml)
    assert saved.attrib == {"version": "2"} and saved.tag == "Container"
    assert name == session + "-x" + key and ref == image
    assert net in ("bridge", "none") and saved.findtext("Network") == net
    assert not saved.findtext("ExtraNetworks") and not saved.findtext(
        "TailscaleEnabled"
    )
    for f in ("Repository", "Name", "WebUI", "ExtraParams", "Shell", "Privileged"):
        assert original.findtext(f) == saved.findtext(f), f
    env = dict(
        TZ="UTC", HOST_OS="Unraid", HOST_HOSTNAME="isolated", HOST_CONTAINERNAME=name
    )
    mounts = {}
    labels = {
        "net.unraid.docker.managed": "dockerman",
        "net.unraid.docker.webui": "https://[IP]:[PORT:3132]",
    }
    args = ["--name=" + name, "--net=" + net, "--pids-limit", "2048"]
    port = None
    for src, dst, decoded in zip(
        original.findall("Config"), saved.findall("Config"), configs, strict=True
    ):
        k = src.get("Target")
        v = src.text or src.get("Default", "")
        if v in ("TEST_ADMIN", "TEST_POSTGRES"):
            assert re.fullmatch("[a-f0-9]{48}", dst.text)
            v = dst.text
        assert (dst.text or "") == v == decoded["Value"], k
        for a in (
            "Target",
            "Name",
            "Mask",
            "Required",
            "Type",
            "Default",
            "Display",
            "Mode",
            "Description",
        ):
            assert src.get(a, "") == dst.get(a) == decoded[a], (key, k, a)
        if src.get("Type") == "Path":
            assert v.startswith(
                "/home/" + session + "/case" + key + "/"
            ) and re.fullmatch("[a-z]+", v.split("/")[-1])
            assert k not in mounts and src.get("Mode") in ["rw", "ro"]
            mounts[k] = (v, src.get("Mode"))
        elif src.get("Type") == "Port":
            assert k == "3132" and v == str(43100 + int(key)) and port is None
            port = v + ":3132/tcp"
        else:
            assert src.get("Type") == "Variable" and k not in env
            env[k] = v
    assert (
        port
        and env.get("AIO_BACKGROUND_TASKS", "") in ("", "false")
        and env.get("AIO_BACKUP_ENABLED", "false") == "false"
    )
    for k, v in env.items():
        args.extend(["-e", k + "=" + v])
    for k, v in labels.items():
        args.extend(["-l", k + "=" + v])
    if net == "bridge":
        args.extend(["-p", port])
    for k, (v, mode) in mounts.items():
        args.extend(["-v", v + ":" + k + ":" + mode])
    args.extend(["--hostname=" + name, image])
    parsed = shlex.split(command)
    assert parsed[:2] == [
        "/usr/local/emhttp/plugins/dynamix.docker.manager/scripts/docker",
        "create",
    ]
    assert parsed[2:] == args, "argv mismatch"
    return parsed[2:], env, mounts, labels


def inspect(key, expected, d):
    args, env, mounts, labels = expected
    h = d["HostConfig"]
    c = d["Config"]
    assert d["State"]["Status"] == "created" and d["Image"] == image
    assert h["NetworkMode"] == "none" and not any(
        h.get(k)
        for k in (
            "PortBindings",
            "PublishAllPorts",
            "Privileged",
            "CapAdd",
            "Devices",
            "VolumesFrom",
        )
    )
    assert (
        h["Memory"] == h["MemorySwap"] == 4294967296
        and h["NanoCpus"] == 1000000000
        and h["PidsLimit"] == 2048
    )
    assert (
        c["Hostname"] == session + "-x" + key
        and d["Name"] == "/" + c["Hostname"]
        and c["StopTimeout"] == 90
    )
    assert c["Labels"]["org.wg.gbrain.field"] == session
    assert all(c["Labels"][k] == v for k, v in labels.items())
    effective = dict(x.split("=", 1) for x in c["Env"])
    assert len(effective) == len(c["Env"]) and all(
        effective.get(k) == v for k, v in env.items()
    )
    for k in (
        "AIO_APPDATA",
        "AIO_GENERATE_SECRETS",
        "AIO_BACKGROUND_TASKS",
        "AIO_BACKUP_ENABLED",
        "AIO_BACKUP_DAILY",
        "AIO_BACKUP_WEEKLY",
        "SOURCE_NAME",
    ):
        assert (k in effective) == (k in env), k
    actual = {
        x["Destination"]: (x["Source"], "rw" if x["RW"] else "ro")
        for x in d["Mounts"]
        if x["Type"] == "bind"
    }
    assert actual == mounts and len(d["Mounts"]) == len(
        {x["Destination"] for x in d["Mounts"]}
    )
    for x in d["Mounts"]:
        if x["Type"] != "bind":
            assert (
                x["Type"] == "volume"
                and x["Destination"]
                in {"/data/aio", "/data/postgres", "/var/lib/gbrain", "/config/caddy"}
                - mounts.keys()
            )
            assert re.fullmatch("[0-9a-f]{64}", x["Name"])


def unique(items):
    obj = dict(items)
    assert len(obj) == len(items)
    return obj


def stable_xml(xml):
    # postToXML writes time() on every save. The PHP driver checks the clock
    # interval. Require a single literal root child and preserve all other bytes.
    root = ET.fromstring(xml)
    (date,) = root.iter("DateInstalled")
    assert root.tag == "Container" and date in root
    assert not date.attrib and not len(date)
    assert re.fullmatch("[1-9][0-9]{9}", date.text or "")
    tag = "<DateInstalled>" + date.text + "</DateInstalled>"
    assert xml.count("<DateInstalled") == 1 and xml.count(tag) == 1
    return xml.replace(tag, "<DateInstalled>@save-time@</DateInstalled>", 1)


def normalized_trace(both, d):
    # Hash only the synthetic fixture. Normalize the two random sentinels,
    # deployment path and image ID after comparing every real value.
    def checksum(value):
        data = json.dumps(value, sort_keys=True, separators=(",", ":"))
        data = data.replace(session, "<session>").replace(image, "<image>")
        for result in both.values():
            for row in result[2]:
                if (
                    row["Target"]
                    in ("GBRAIN_ADMIN_BOOTSTRAP_TOKEN", "POSTGRES_PASSWORD")
                    and row["Value"]
                ):
                    assert re.fullmatch("[0-9a-f]{48}", row["Value"])
                    data = data.replace(row["Value"], "@" + row["Target"] + "@")
        return "sha256:" + hashlib.sha256(data.encode()).hexdigest()

    result = {
        name: checksum(
            {
                net: stable_xml(row[0]) if index == 0 else row[index]
                for net, row in both.items()
            }
        )
        for index, name in enumerate(("xml", "argv", "fields"))
    }
    result["engine"] = checksum(
        dict(
            mounts=sorted(
                (
                    x["Type"],
                    x["Destination"],
                    x["RW"],
                    x["Source"] if x["Type"] == "bind" else "",
                )
                for x in d["Mounts"]
            ),
            network=d["HostConfig"]["NetworkMode"],
            ports=d["HostConfig"]["PortBindings"],
            env=sorted(d["Config"]["Env"]),
            privileged=d["HostConfig"]["Privileged"],
            user=d["Config"]["User"],
            entrypoint=d["Config"]["Entrypoint"],
            cmd=d["Config"]["Cmd"],
        )
    )
    return result


def main():
    os.umask(0o077)
    rows = json.loads(Path("state/rendered").read_bytes(), object_pairs_hook=unique)
    matrix = json.loads((root / "matrix.json").read_bytes(), object_pairs_hook=unique)
    assert set(rows) == {"case" + k for k in matrix}
    for key, meta in matrix.items():
        print("OBS verify", key, flush=True)
        both = rows["case" + key]
        assert set(both) == {"bridge", "none"}
        validate(key, "bridge", both["bridge"])
        expected = validate(key, "none", both["none"])
        if sys.argv[1] == "prepare":
            args = expected[0]
            for change in (
                " --unexpected",
                " --net=host",
                " -v fake:/bad",
                " --unknown-extra",
            ):
                bad = json.loads(json.dumps(both["none"]))
                bad[1][0] += change
                try:
                    validate(key, "none", bad)
                except AssertionError:
                    continue
                raise RuntimeError("accepted command drift")
            for change in ("mask", "duplicate", "value", "port"):
                bad = json.loads(json.dumps(both["bridge"]))
                doc = ET.fromstring(bad[0])
                masked = next(
                    x for x in doc.findall("Config") if x.get("Mask") == "true"
                )
                if change == "mask":
                    masked.set("Mask", "false")
                if change == "duplicate":
                    doc.append(masked)
                if change == "value":
                    masked.text = "incompatible"
                if change == "port":
                    bad[1][0] = bad[1][0].replace(":3132/tcp", ":3131/tcp")
                bad[0] = ET.tostring(doc, encoding="unicode")
                try:
                    validate(key, "bridge", bad)
                except (AssertionError, ValueError):
                    continue
                raise RuntimeError("accepted XML or port drift")
            if key != "00":
                # Four historical forms bound /data/aio, but did not select it
                # on an EMPTY .890 installation. Reproduce the native populated
                # baseline. Never append the override on either candidate boot.
                init = []
                if key in ("04", "05", "06", "07"):
                    assert (
                        "/data/aio" in expected[2] and "AIO_APPDATA" not in expected[1]
                    )
                    init = ["-e", "AIO_APPDATA=/data/aio"]
                seed = (
                    args[:-1]
                    + init
                    + [
                        "dub19/gbrain-aio@sha256:0a6567426e9fc7c5c3a0948973e09d1e3c7f75b8e8b6b015c7dfef4408a90843"
                        if key in ("01", "02", "03", "04")
                        else "dub19/gbrain-aio@sha256:5c2baaf7ede3f0cd1621b5a812ec1f043eb8bb066fd96abf3c4c98224c7291d8"
                    ]
                )
                Path("state/" + key + ".seed").write_bytes(
                    b"".join(x.encode() + b"\0" for x in seed)
                )
            with Path("state/" + key + ".args").open("xb") as f:
                for word in args:
                    assert "\0" not in word
                    f.write(word.encode() + b"\0")
        else:
            assert sys.argv[1] == "inspect"
            (d,) = json.loads(
                Path("state/" + key + ".inspect").read_bytes(), object_pairs_hook=unique
            )
            inspect(key, expected, d)
            Path("state/" + key + ".trace").write_text(
                json.dumps(normalized_trace(both, d))
            )
            print("OBS parity", key, meta["fields"], meta["masks"], flush=True)


if __name__ == "__main__":
    main()
