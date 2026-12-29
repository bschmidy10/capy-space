"""macos/signing-identity.sh picks the certificate a local or release build is signed with."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "macos" / "signing-identity.sh"
DEVELOPER_ID = "A" * 40
APPLE_DEVELOPMENT = "B" * 40
KEYCHAIN = f'''  1) {APPLE_DEVELOPMENT} "Apple Development: Someone (ZZZZZZZZZZ)"
  2) {DEVELOPER_ID} "Developer ID Application: Someone (ABCDE12345)"
     2 valid identities found
'''


@unittest.skipIf(os.name == "nt" or not shutil.which("bash"), "Mac build script")
class SigningIdentity(unittest.TestCase):
    def pick(self, keychain, identity=None):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "identities").write_text(keychain)
            stub = Path(folder) / "security"
            stub.write_text(f'#!/bin/sh\ncat "{folder}/identities"\n')
            stub.chmod(0o755)
            env = {k: v for k, v in os.environ.items() if k != "CODESIGN_IDENTITY"}
            env["PATH"] = folder + os.pathsep + env["PATH"]
            if identity is not None:
                env["CODESIGN_IDENTITY"] = identity
            run = subprocess.run(
                ["bash", "-euo", "pipefail", "-c",
                 'source "$1" >/dev/null; echo "$CODESIGN_IDENTITY|$CODESIGN_TEAM"', "bash", str(SCRIPT)],
                env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stderr)
            return run.stdout.strip()

    def test_a_local_build_uses_the_developer_id_in_the_keychain(self):
        self.assertEqual(self.pick(KEYCHAIN), f"{DEVELOPER_ID}|ABCDE12345")

    def test_no_developer_id_signs_ad_hoc(self):
        self.assertEqual(self.pick("     0 valid identities found\n"), "-|")
        self.assertEqual(self.pick(KEYCHAIN.splitlines()[0]), "-|")

    def test_ad_hoc_can_be_chosen(self):
        self.assertEqual(self.pick(KEYCHAIN, "-"), "-|")

    def test_a_release_certificate_given_by_hash_still_yields_its_team(self):
        self.assertEqual(self.pick(KEYCHAIN, DEVELOPER_ID.lower()), f"{DEVELOPER_ID.lower()}|ABCDE12345")

    def test_a_certificate_given_by_name(self):
        name = "Developer ID Application: Someone (ABCDE12345)"
        self.assertEqual(self.pick("", name), f"{name}|ABCDE12345")


if __name__ == "__main__":
    unittest.main()
