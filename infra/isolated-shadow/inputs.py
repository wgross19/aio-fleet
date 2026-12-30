"""Fetch public fixtures only and check exact file identities before using them."""

from pathlib import Path
import hashlib
import json
import urllib.request
import time

if not __debug__:
    raise SystemExit(1)


def fetch(name, source, digest):
    for attempt in range(3):
        try:
            with urllib.request.urlopen(
                "https://raw.githubusercontent.com/" + source, timeout=30
            ) as response:
                data = response.read(524288)
            break
        except OSError:
            if attempt == 2:
                raise
            time.sleep(3)
    assert hashlib.sha256(data).hexdigest() == digest
    (root / name).write_bytes(data)


kit = Path(__file__).resolve().parent.parent / "dind-compat" / "v1"
root = Path("inputs")
root.mkdir(mode=0o700)
for key, row in json.loads((kit / "matrix.json").read_bytes()).items():
    repo = "gbrain-aio" if key == "00" else "awesome-unraid"
    fetch(
        key + ".xml", f"wgross19/{repo}/{row['revision']}/gbrain-aio.xml", row["source"]
    )
prefix = "unraid/webgui/7.4.1/emhttp/plugins/dynamix.docker.manager/include/"
fetch(
    "Helpers.php",
    prefix + "Helpers.php",
    "a6f4529e40767e574fc23a868cf343ff0f98fd5aa5432265283c328178c715c2",
)
fetch(
    "CreateDocker.php",
    prefix + "CreateDocker.php",
    "2d1f0807d8b60d40fa4b3ed2c26fb4302947ca69b09d70c0f07327f90a295da0",
)
