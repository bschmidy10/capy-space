"""Past chats persist only as encrypted conversation text."""
from pathlib import Path
import sys
import tempfile
import unittest
import unittest.mock

try:
    from cryptography.fernet import Fernet
except ImportError:
    Fernet = None

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import chatarchive
import workspaces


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
        self.assertEqual(chatarchive.list_chats(self.data, self.crypto.decrypt, lambda: None, "TITLE ANSWER"), [saved])
        self.assertEqual(chatarchive.list_chats(self.data, self.crypto.decrypt, lambda: None, "unmatched"), [])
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

    def keep(self, chat_id=None, title="First question", messages=None):
        return chatarchive.keep_chat(self.data, chat_id, title, messages or self.fixture,
                                     self.crypto.encrypt, self.crypto.decrypt, lambda: None)

    def test_kept_chats_update_in_place_and_keep_a_given_title(self):
        first = self.keep()
        self.assertEqual(first["title"], "First question")
        longer = self.fixture + [{"role": "user", "content": "A follow-up"}, {"role": "assistant", "content": "More"}]
        again = self.keep(first["id"], "Ignored while the title is automatic?", longer)
        self.assertEqual(again["id"], first["id"])
        self.assertEqual(again["title"], "Ignored while the title is automatic?")
        renamed = chatarchive.rename_chat(self.data, first["id"], "  My   project  ", self.crypto.encrypt,
                                          self.crypto.decrypt, lambda: None)
        self.assertEqual(renamed["title"], "My project")
        self.keep(first["id"], "Not this title", longer)
        value = chatarchive.get_chat(self.data, first["id"], self.crypto.decrypt, lambda: None)
        self.assertEqual(value["title"], "My project")
        self.assertEqual([m["content"] for m in value["messages"]][-1], "More")
        self.assertNotIn("image", value["messages"][1])
        self.assertEqual(len(list(self.data.rglob("*.chat"))), 1)
        self.assertNotIn(b"A follow-up", next(self.data.rglob("*.chat")).read_bytes())

    def test_pinned_chats_list_first_and_survive_the_limit(self):
        with unittest.mock.patch.object(chatarchive, "MAX_ARCHIVES", 3):
            pinned = self.keep(title="Oldest, pinned")
            chatarchive.pin_chat(self.data, pinned["id"], True, self.crypto.encrypt, self.crypto.decrypt, lambda: None)
            second = self.keep(title="Second")
            third = self.keep(title="Third")
            fourth = self.keep(title="Fourth")
            rows = chatarchive.list_chats(self.data, self.crypto.decrypt, lambda: None)
            self.assertEqual([r["title"] for r in rows], ["Oldest, pinned", "Fourth", "Third"])
            self.assertTrue(rows[0]["pinned"])
            self.assertNotIn(second["id"], [r["id"] for r in rows])
            for row in (third, fourth):
                chatarchive.pin_chat(self.data, row["id"], True, self.crypto.encrypt, self.crypto.decrypt, lambda: None)
            with self.assertRaises(ValueError):
                self.keep(title="No room")
        with self.assertRaises(ValueError):
            chatarchive.pin_chat(self.data, pinned["id"], "yes", self.crypto.encrypt, self.crypto.decrypt, lambda: None)

    def test_a_deleted_chat_comes_back_under_a_new_id_and_long_chats_keep_the_newest_turns(self):
        first = self.keep()
        chatarchive.delete_chat(self.data, first["id"], lambda: None)
        again = self.keep(first["id"])
        self.assertNotEqual(again["id"], first["id"])
        many = [{"role": ("user", "assistant")[i % 2], "content": f"turn {i} " + "x" * 3000} for i in range(260)]
        kept = self.keep(again["id"], messages=many)
        value = chatarchive.get_chat(self.data, kept["id"], self.crypto.decrypt, lambda: None)
        self.assertLessEqual(len(value["messages"]), chatarchive.MAX_MESSAGES)
        self.assertTrue(value["messages"][-1]["content"].startswith("turn 259 "))
        with self.assertRaises(ValueError):
            self.keep(messages=[{"role": "system", "content": "no"}])
        with self.assertRaises(ValueError):
            self.keep(title="   ")

    def test_a_lock_while_updating_leaves_the_kept_chat_as_it_was(self):
        first = self.keep()
        def locked():
            raise PermissionError("fixture locked")
        with self.assertRaises(PermissionError):
            chatarchive.keep_chat(self.data, first["id"], "Changed", self.fixture + self.fixture,
                                  self.crypto.encrypt, self.crypto.decrypt, locked)
        value = chatarchive.get_chat(self.data, first["id"], self.crypto.decrypt, lambda: None)
        self.assertEqual(len(value["messages"]), 2)
        self.assertEqual([p.name for p in (self.data / "saved-chats").iterdir()], [first["id"] + ".chat"])

    def test_workspace_entries_stay_encrypted_and_require_the_same_snapshot(self):
        bookmark = {"kind": "bookmarks", "action": "save", "name": "Project reference", "id": 19, "ts": 200.5}
        history = {"kind": "history", "action": "save", "name": "My week", "value": {"app": "Fixture", "days": 7}}
        update = lambda body=None, check=lambda: None: workspaces.update(
            self.data, self.crypto.decrypt, self.crypto.encrypt, check, body,
            frame=lambda row, seconds: (row, seconds) == (19, 200.5))
        with self.assertRaises(ValueError):
            update({**bookmark, "ts": 100.5})
        update(bookmark)
        update(history)
        sealed = (self.data / "workspace.capy").read_bytes()
        self.assertNotIn(b"Project reference", sealed)
        self.assertNotIn(b"Fixture", sealed)
        self.assertEqual(update()["bookmarks"], {"Project reference": {"id": 19, "ts": 200.5}})
        self.assertEqual(update()["history"]["My week"], history["value"])

        def locked():
            raise PermissionError("the fixture was locked")
        with self.assertRaises(PermissionError):
            update(check=locked)


if __name__ == "__main__":
    unittest.main()
