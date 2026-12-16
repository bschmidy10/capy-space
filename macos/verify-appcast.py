"""Check that a Sparkle feed advertises the exact release artifact and embedded signing key."""

import base64
import os
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


SPARKLE = "{http://www.andymatuschak.org/xml-namespaces/sparkle}"


def verify(feed: Path, dmg: Path, download_prefix: str) -> None:
    items = ET.parse(feed).findall("./channel/item")
    if len(items) != 1:
        raise ValueError("Expected the single stable release in appcast.xml")
    item = items[0]
    if item.findtext(f"{SPARKLE}version") != os.environ["CAPY_RELEASE_BUILD"]:
        raise ValueError("The appcast build number does not match the release")
    if item.findtext(f"{SPARKLE}shortVersionString") != os.environ["CAPY_RELEASE_VERSION"]:
        raise ValueError("The appcast marketing version does not match the release")

    notes = item.findtext(f"{SPARKLE}fullReleaseNotesLink") or ""
    if not notes.startswith("https://github.com/"):  # Sparkle's update window links here for "what's new"
        raise ValueError("The appcast has no release notes link")

    enclosure = item.find("enclosure")
    if enclosure is None or enclosure.get("url") != f"{download_prefix}{dmg.name}":
        raise ValueError("The appcast does not reference the release disk image")
    if enclosure.get("length") != str(dmg.stat().st_size):
        raise ValueError("The appcast disk image size does not match the release")
    public_key = base64.b64decode(os.environ["CAPY_SPARKLE_PUBLIC_KEY"], validate=True)
    signature = base64.b64decode(enclosure.attrib[f"{SPARKLE}edSignature"], validate=True)
    Ed25519PublicKey.from_public_bytes(public_key).verify(signature, dmg.read_bytes())


if __name__ == "__main__":
    verify(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])
    print("Verified the appcast archive, release version, and signature.")
