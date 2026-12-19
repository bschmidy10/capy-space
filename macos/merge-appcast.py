"""Build the beta update feed: the newest beta and the newest regular release from signed Sparkle feeds.

    python3 merge-appcast.py --out beta-appcast.xml [--beta NEW_BETA.xml] [FEED.xml ...]

Every input is a feed generate_appcast wrote (one release each) or a beta feed this script wrote before. Items from
--beta are marked <sparkle:channel>beta</sparkle:channel>; the app only reads beta items while Get Beta Updates is on.
A beta older than the newest regular release is dropped, so people on beta move to that release. The output is
unsigned (any feed signature in the inputs is a comment and is dropped): sign it with Sparkle's sign_update.
"""
import argparse
import copy
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

SPARKLE_NS = "http://www.andymatuschak.org/xml-namespaces/sparkle"
DC_NS = "http://purl.org/dc/elements/1.1/"
SPARKLE = "{%s}" % SPARKLE_NS
ET.register_namespace("sparkle", SPARKLE_NS)
ET.register_namespace("dc", DC_NS)


def _build(item):
    value = item.findtext(f"{SPARKLE}version") or ""
    if not value.isdigit():
        raise ValueError(f"Feed item without a numeric sparkle:version: {value!r}")
    return int(value)


def _channel(item):
    return (item.findtext(f"{SPARKLE}channel") or "").strip() or "stable"


def _check(item):
    enclosure = item.find("enclosure")
    if enclosure is None or not (enclosure.get("url") or "").startswith("https://"):
        raise ValueError("Feed item without an https enclosure")
    if not enclosure.get(f"{SPARKLE}edSignature"):
        raise ValueError("Feed item without an EdDSA signature")


def read_items(path, *, beta=False):
    out = []
    for original in ET.parse(path).findall("./channel/item"):
        was_beta = _channel(original) == "beta"  # an item already marked beta in an earlier beta feed stays beta
        item = copy.deepcopy(original)
        _check(item)
        for old in item.findall(f"{SPARKLE}channel"):
            item.remove(old)
        if beta or was_beta:
            ET.SubElement(item, f"{SPARKLE}channel").text = "beta"
        out.append(item)
    return out


def merge(stable_and_old, new_beta=()):
    items = []
    for path in stable_and_old:
        items += read_items(path)
    for path in new_beta:
        items += read_items(path, beta=True)
    newest = {}
    for item in items:
        channel = _channel(item)
        if channel not in newest or _build(item) > _build(newest[channel]):
            newest[channel] = item
    if "beta" in newest and "stable" in newest and _build(newest["beta"]) <= _build(newest["stable"]):
        del newest["beta"]
    if not newest:
        raise ValueError("No releases to publish in the beta feed")
    return sorted(newest.values(), key=_build, reverse=True)


def write(items, out):
    rss = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = "Capy Space (beta)"
    for item in items:
        channel.append(item)
    ET.indent(rss)
    Path(out).write_bytes(ET.tostring(rss, encoding="utf-8", xml_declaration=True) + b"\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True)
    parser.add_argument("--beta", action="append", default=[], help="feed of a new beta build")
    parser.add_argument("feeds", nargs="*", help="regular release feeds and the current beta feed")
    args = parser.parse_args(argv)
    items = merge(args.feeds, args.beta)
    write(items, args.out)
    for item in items:
        print(f"{_channel(item)}: {item.findtext(f'{SPARKLE}shortVersionString')} (build {_build(item)})")


if __name__ == "__main__":
    sys.exit(main())
