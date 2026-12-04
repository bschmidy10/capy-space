"""Compare the built Rust fixture CLI with production clipstore on synthetic bytes and :memory: SQLite."""
from contextlib import closing
from pathlib import Path
import sqlite3
import struct
import subprocess
import sys
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[3] / "app"
sys.path.insert(0, str(APP))
import clipstore


def run(binary, args, data):
    return subprocess.run([str(binary), *args], input=data, capture_output=True, check=True).stdout


class Differential(unittest.TestCase):
    def test_digest(self):
        for kind in ("text", "files", "rich", "image"):
            for n in (0, 1, 46, 47, 54, 55, 56, 63, 64, 65, 127, 128, 129, 19871):
                text = "R\u00e9sum\u00e9 \U0001f9ab" + "a" * n
                payload = b"" if kind == "text" else bytes(range(251)) * 3
                data = text.encode()
                frame = struct.pack(">I", len(data)) + data + payload
                with self.subTest(kind=kind, length=n):
                    actual = bytes.fromhex(run(self.binary, ["digest", kind], frame).decode("ascii"))
                    self.assertEqual(actual, clipstore._python_digest(kind, text, payload))

    def test_budget_and_expiry(self):
        for command in (["prune", "2", "20000"], ["prune", "9", "4000"], ["prune", "0", "0"], ["expire", "3"]):
            with self.subTest(command=command), patch.object(clipstore.nativeclipboard, "installed", return_value=None), closing(sqlite3.connect(":memory:")) as c:
                clipstore.initialize(c)
                for stamp, txt in [(1, "legacy"), (2, "pin"), (2, "blue"), (3, "indigo"), (3, "violet")]:
                    cid = clipstore.record(c, "text", txt, None, stamp, "Demo", "fixture", bytes)
                    if txt == "legacy":
                        with c:
                            c.execute("UPDATE clips SET legacy=1 WHERE id=?", (cid,))
                    if txt == "pin":
                        with c:
                            clipstore.set_pin(c, cid, True)
                clipstore.record(c, "image", "Fixture image", clipstore.PNG + b"a" * 1800, 3,
                                 "Paint", None, lambda b: b"fixture-envelope" + b)
                rows = c.execute("SELECT id, ts, pinned, legacy, cost, coalesce(length(protected),0) "
                                 "FROM clips LEFT JOIN clip_payloads USING (id)").fetchall()
                before = {r[0] for r in rows}
                wire = "".join("\t".join(map(str, row)) + "\n" for row in rows).encode("ascii")
                rust = {int(line) for line in run(self.binary, command, wire).splitlines()}
                if command[0] == "prune":
                    with patch.object(clipstore, "MAX_UNPINNED", int(command[1])), \
                         patch.object(clipstore, "MAX_UNPINNED_BYTES", int(command[2])):
                        clipstore.prune(c)
                else:
                    clipstore.expire(c, float(command[1]))
                after = {r[0] for r in c.execute("SELECT id FROM clips")}
                self.assertEqual(rust, before - after)


if __name__ == "__main__":
    Differential.binary = Path(sys.argv.pop(1)).resolve(strict=True)
    unittest.main()
