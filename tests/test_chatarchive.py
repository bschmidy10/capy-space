"""Saved conversations persist only as encrypted, explicitly saved text."""
from pathlib import Path
import sys
import tempfile
import unittest

try:
    from cryptography.fernet import Fernet
except ImportError:
    Fernet = None

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import chatarchive


@unittest.skipUnless(Fernet, "requires cryptography for the disposable test archive")
class SavedChats(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.crypto = Fernet(Fernet.generate_key())
        self.fixture = [{"role": "user", "content": "A fixture question"},
                        {"role": "assistant", "content": "A fixture answer", "image": "should not persist"}]

    def test_save_open_exportable_text_and_delete(self):
        saved = chatarchive.save_chat(self.data, "A fixture title", self.fixture, self.crypto.encrypt, lambda: None)
        raw = next(self.data.rglob("*.chat")).read_bytes()
        self.assertNotIn(b"A fixture title", raw)
        self.assertNotIn(b"A fixture answer", raw)
        self.assertEqual(chatarchive.list_chats(self.data, self.crypto.decrypt, lambda: None), [saved])
        value = chatarchive.get_chat(self.data, saved["id"], self.crypto.decrypt, lambda: None)
        self.assertNotIn("image", value["messages"][1])
        self.assertEqual(value["messages"][1]["content"], "A fixture answer")
        def expired():
            raise PermissionError("fixture locked")
        with self.assertRaises(PermissionError):
            chatarchive.get_chat(self.data, saved["id"], self.crypto.decrypt, expired)
        with self.assertRaises(ValueError):
            chatarchive.delete_chat(self.data, "../fixture", lambda: None)
        chatarchive.delete_chat(self.data, saved["id"], lambda: None)
        self.assertEqual(chatarchive.list_chats(self.data, self.crypto.decrypt, lambda: None), [])

    def test_lock_during_encryption_prevents_publication(self):
        valid = True
        def encrypt(payload):
            nonlocal valid
            valid = False
            return self.crypto.encrypt(payload)
        def check():
            if not valid:
                raise PermissionError("fixture locked")
        with self.assertRaises(PermissionError):
            chatarchive.save_chat(self.data, "Fixture", self.fixture, encrypt, check)
        self.assertEqual(list((self.data / "saved-chats").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
