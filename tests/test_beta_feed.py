"""The beta update feed: newest beta plus newest regular release, beta items marked, stale betas dropped."""
import importlib.util
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET

SCRIPT = Path(__file__).resolve().parents[1] / "macos" / "merge-appcast.py"
spec = importlib.util.spec_from_file_location("merge_appcast", SCRIPT)
merge_appcast = importlib.util.module_from_spec(spec)
spec.loader.exec_module(merge_appcast)
SPARKLE = merge_appcast.SPARKLE


def feed(build, version, tag, signed=True):
    signature = 'sparkle:edSignature="c2lnbmF0dXJl"' if signed else ""
    return f"""<?xml version="1.0" encoding="utf-8"?>
<rss xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle" version="2.0"><channel><title>Capy Space</title>
<item><title>{version}</title><sparkle:version>{build}</sparkle:version>
<sparkle:shortVersionString>{version}</sparkle:shortVersionString>
<sparkle:fullReleaseNotesLink>https://github.com/o/r/releases/tag/{tag}</sparkle:fullReleaseNotesLink>
<enclosure url="https://github.com/o/r/releases/download/{tag}/Capy-Space-macOS.dmg" length="10" type="application/octet-stream" {signature}/>
</item></channel></rss>
<!-- sparkle-signatures:
edSignature: feedsignature
length: 100
-->
"""


class BetaFeedTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)

    def write(self, name, text):
        path = self.dir / name
        path.write_text(text, encoding="utf-8")
        return path

    def items(self, path):
        root = ET.parse(path).getroot()
        return [(item.findtext(f"{SPARKLE}version"), item.findtext(f"{SPARKLE}channel"))
                for item in root.findall("./channel/item")]

    def test_new_beta_joins_the_stable_release(self):
        stable = self.write("stable.xml", feed(100010, "1.2.0", "v1.2.0"))
        beta = self.write("beta.xml", feed(100020, "1.3.0", "v1.3.0-beta.1"))
        out = self.dir / "beta-appcast.xml"
        merge_appcast.main(["--out", str(out), "--beta", str(beta), str(stable)])
        self.assertEqual(self.items(out), [("100020", "beta"), ("100010", None)])
        text = out.read_text(encoding="utf-8")
        self.assertNotIn("sparkle-signatures", text)  # sign_update signs the new feed
        self.assertIn("xmlns:sparkle=", text)
        self.assertIn('sparkle:edSignature="c2lnbmF0dXJl"', text)

    def test_newer_stable_replaces_the_old_beta(self):
        first = self.dir / "first.xml"
        merge_appcast.main(["--out", str(first), "--beta", str(self.write("b.xml", feed(100020, "1.3.0", "v1.3.0-beta.1"))),
                            str(self.write("s.xml", feed(100010, "1.2.0", "v1.2.0")))])
        out = self.dir / "second.xml"
        merge_appcast.main(["--out", str(out), str(first), str(self.write("s2.xml", feed(100030, "1.3.0", "v1.3.0")))])
        self.assertEqual(self.items(out), [("100030", None)])

    def test_newest_beta_wins_and_stays_marked(self):
        first = self.dir / "first.xml"
        merge_appcast.main(["--out", str(first), "--beta", str(self.write("b1.xml", feed(100020, "1.3.0", "v1.3.0-beta.1")))])
        out = self.dir / "second.xml"
        merge_appcast.main(["--out", str(out), "--beta", str(self.write("b2.xml", feed(100025, "1.3.0", "v1.3.0-beta.2"))),
                            str(first)])
        self.assertEqual(self.items(out), [("100025", "beta")])
        again = self.dir / "third.xml"
        merge_appcast.main(["--out", str(again), str(out)])
        self.assertEqual(self.items(again), [("100025", "beta")])

    def test_unsigned_items_are_refused(self):
        with self.assertRaises(ValueError):
            merge_appcast.main(["--out", str(self.dir / "x.xml"), str(self.write("u.xml", feed(1, "1.0.0", "v1.0.0", signed=False)))])
        with self.assertRaises(ValueError):
            merge_appcast.main(["--out", str(self.dir / "x.xml")])


if __name__ == "__main__":
    unittest.main()
