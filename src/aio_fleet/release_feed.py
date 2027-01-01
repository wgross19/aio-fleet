"""Require an independent primary CA listing and exact public files before closure."""

import html
import http.client
import json
import re
import time
from datetime import datetime

from defusedxml.ElementTree import fromstring

from aio_fleet.journal import transaction
from aio_fleet.promotion import Hold
from aio_fleet.publisher_policy import destinations
from aio_fleet.qualified_transfer import digest
from aio_fleet.release_chain import CATALOG
from aio_fleet.sealed_transfer import _unique

HOST = "assets.ca.unraid.net"
PATH = "/feed/applicationFeed.json"
RAW = "raw.githubusercontent.com"
PREFIX = "/" + CATALOG + "/main/"
FIELDS = (
    "Name",
    "Repository",
    "Registry",
    "WebUI",
    "Network",
    "Privileged",
    "Shell",
    "Icon",
    "Support",
    "Project",
    "Overview",
    "Requires",
    "ExtraSearchTerms",
    "TemplateURL",
)
ATTRIBUTES = (
    "Type",
    "Target",
    "Mode",
    "Required",
    "Mask",
    "Default",
    "Description",
    "Display",
    "Name",
)


def fetch(host, path, limit):
    client = http.client.HTTPSConnection(host, timeout=75)
    try:
        headers = {
            "User-Agent": "wgross19/awesome-unraid CA catalog checker",
            "Accept": "application/json" if host == HOST else "*/*",
        }
        client.request("GET", path, headers=headers)
        with client.getresponse() as response:
            if response.status != 200:
                raise Hold(f"Public listing unavailable ({response.status})")
            value = response.read(limit + 1)
            if not 0 < len(value) <= limit:
                raise Hold("Invalid public listing length")
            return value
    finally:
        client.close()


def clean(value, prose=False):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise Hold("Non-text listing field")
    if not prose:
        return value.strip()
    return " ".join(
        re.sub(r"<br\s*/?>", " ", html.unescape(value), flags=re.IGNORECASE).split()
    ).translate(str.maketrans("", "", "<>"))


def field(attributes, value):
    return tuple(clean(attributes.get(k), k == "Description") for k in ATTRIBUTES) + (
        clean(value),
    )


class PendingScan(Hold):
    """A valid timestamp predates the merge. Never accept this as delivery."""


def compare(repo, assets, feed, merged_at, now):
    name = repo.name
    docker, _ = destinations(name)
    icon = (
        "icons/"
        + {
            "fastcrw-aio": "fastcrw-aio",
            "gbrain-aio": "gbrain",
            "honcho-aio": "honcho",
        }[name]
        + ".png"
    )
    return compare_listing(name, docker, icon, assets, feed, merged_at, now)


def compare_listing(name, docker, icon, assets, feed, merged_at, now):
    """Compare data only. Production resolves the destination and paths above."""
    xml = name + ".xml"
    if set(assets) != {xml, icon} or not assets[icon].startswith(b"\x89PNG\r\n\x1a\n"):
        raise Hold("Unexpected catalog file set")
    root = fromstring(assets[xml], forbid_dtd=True)
    url = "https://" + RAW + PREFIX + xml
    if (
        root.findtext("TemplateURL") != url
        or root.findtext("Icon") != "https://" + RAW + PREFIX + icon
    ):
        raise Hold("Unexpected raw template or icon link")
    raw = feed["last_updated_timestamp"]
    if type(raw) not in (int, str) or not re.fullmatch(r"[1-9][0-9]{0,11}", str(raw)):
        raise Hold("Invalid primary scan timestamp")
    timestamp = int(raw)
    merged = datetime.fromisoformat(merged_at)
    if not merged.tzinfo or timestamp > now + 300 or now - timestamp > 86400:
        raise Hold("Primary feed is pending a fresh scan after this catalog merge")
    if timestamp < merged.timestamp():
        raise PendingScan(
            "Primary feed is pending a fresh scan after this catalog merge"
        )
    apps = feed["applist"]
    if isinstance(apps, dict):
        apps = list(apps.values())
    if not isinstance(apps, list):
        raise Hold("Missing public feed")
    matched = [a for a in apps if isinstance(a, dict) and a.get("TemplateURL") == url]
    if len(matched) != 1:
        raise Hold("No unique primary CA listing")
    row = matched[0]
    if (
        root.findtext("Name") != name
        or root.findtext("Repository", "").removesuffix(":latest") != docker
        or root.findtext("Privileged") != "false"
        or any(
            str(row.get(k, "false")).lower() not in ("0", "false")
            for k in ("Blacklist", "Deprecated")
        )
        or str(row.get("ChangeLogPresent")) != "1"
        or not clean(root.findtext("Changes"))
    ):
        raise Hold("Wrong, unavailable or incomplete listing")
    checked = {}
    for k in FIELDS + (("Changes",) if "Changes" in row else ()):
        prose = k in ("Overview", "Requires", "Changes")
        expected = clean(root.findtext(k), prose)
        actual = clean(row.get(k), prose)
        if k == "Repository":
            expected, actual = (
                expected.removesuffix(":latest"),
                actual.removesuffix(":latest"),
            )
        if not expected or expected != actual:
            raise Hold("Primary feed field differs: " + k)
        checked[k] = actual
    categories = sorted(
        k.replace(":", "-") for k in root.findtext("Category", "").split()
    )
    if not categories or sorted(row["CategoryList"]) != categories:
        raise Hold("Primary feed categories differ")
    fields = sorted(field(c.attrib, c.text) for c in root.findall("Config"))
    if (
        not fields
        or not isinstance(row["Config"], list)
        or sorted(field(c["@attributes"], c.get("value")) for c in row["Config"])
        != fields
    ):
        raise Hold("Primary feed settings differ")
    return {
        "source": "https://" + HOST + PATH,
        "updated": timestamp,
        "url": url,
        "changes": "feed-and-template" if "Changes" in row else "linked-template",
        "listing": transaction([checked, categories, fields]),
        "settings": len(fields),
        "files": {k: digest(v) for k, v in assets.items()},
    }


def verify(repo, assets, merged_at, *, get=fetch, now=time.time):
    feed = json.loads(get(HOST, PATH, 128 * 1024**2), object_pairs_hook=_unique)
    result = compare(repo, assets, feed, merged_at, now())
    # Never request URLs supplied by feed records. Compare exact public bytes
    # even when the feed omits changes or leaves an unchanged icon in place.
    for name, data in assets.items():
        if get(RAW, PREFIX + name, 4 * 1024**2) != data:
            raise Hold("Served template or icon still differs")
    return result
