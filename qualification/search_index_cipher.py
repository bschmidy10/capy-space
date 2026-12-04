"""Verify SQLCipher can copy the shipped FTS schemas using disposable data."""
import ast
from contextlib import closing
from pathlib import Path
import secrets
import sqlite3
from tempfile import TemporaryDirectory

from sqlcipher3 import dbapi2 as cipher


APP = Path(__file__).resolve().parents[1] / "app"
MARKER = "CapyCipherQualificationFixture"


def schema(filename):
    source = ast.parse((APP / filename).read_text(encoding="utf-8"))
    assignment, = (node for node in source.body if isinstance(node, ast.Assign)
                   and any(isinstance(target, ast.Name) and target.id == "SCHEMA" for target in node.targets))
    return ast.literal_eval(assignment.value)


def copy_encrypted(source, candidate, key):
    with closing(cipher.connect(str(source))) as db:
        version, = db.execute("PRAGMA user_version").fetchone()
        db.execute("ATTACH DATABASE ? AS encrypted KEY ?", (str(candidate), key))
        db.execute("SELECT sqlcipher_export('encrypted')").fetchone()
        db.execute(f"PRAGMA encrypted.user_version={version}")
        db.commit()
        db.execute("DETACH DATABASE encrypted")


def verify_copy(folder, filename, seed, query, remove, update_index=None):
    source = folder / f"{filename}.plain.db"
    candidate = folder / f"{filename}.encrypted.db"
    with closing(sqlite3.connect(source)) as db, db:
        db.executescript(schema(filename))
        seed(db)
        db.execute("PRAGMA user_version=3")
        assert db.execute(query, (MARKER,)).fetchall() == [(1,)]
    original = source.read_bytes()
    assert MARKER.encode() in original

    key = "x'" + secrets.token_hex(32) + "'"
    copy_encrypted(source, candidate, key)
    assert source.read_bytes() == original
    assert not candidate.read_bytes().startswith(b"SQLite format 3\0")
    assert MARKER.encode() not in candidate.read_bytes()

    with closing(cipher.connect(str(candidate))) as db:
        try:
            db.execute("SELECT count(*) FROM sqlite_master").fetchone()
        except cipher.DatabaseError:
            pass
        else:
            raise AssertionError("The encrypted database opened without its key")

    with closing(cipher.connect(str(candidate))) as db, db:
        # The key is a generated 32-byte hex value, confined to this temporary test process.
        db.execute(f'PRAGMA key = "{key}"')
        assert db.execute("PRAGMA cipher_version").fetchone()[0]
        assert db.execute("PRAGMA user_version").fetchone() == (3,)
        assert not db.execute("PRAGMA cipher_integrity_check").fetchall()
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert db.execute(query, (MARKER,)).fetchall() == [(1,)]
        db.execute(remove)
        if update_index is not None:
            db.execute(update_index)
        assert db.execute(query, (MARKER,)).fetchall() == []


def seed_history(db):
    db.execute("INSERT INTO frames(id, ts, app, title, path, text, emb) VALUES (1, 1, 'Fixture', 'Note', '1', ?, ?)",
               (MARKER, b"vector"))


def seed_files(db):
    db.execute("INSERT INTO files(id, path, name) VALUES (1, 'fixture.txt', 'fixture.txt')")
    db.execute("INSERT INTO chunks(id, file_id, idx, text, emb) VALUES (1, 1, 0, ?, ?)", (MARKER, b"vector"))
    db.execute("INSERT INTO chunks_fts(rowid, text, name) VALUES (1, ?, 'fixture.txt')", (MARKER,))


def main():
    with TemporaryDirectory(prefix="capy-cipher-fixture-") as tmp:
        folder = Path(tmp)
        verify_copy(folder, "myrecall.py", seed_history, "SELECT rowid FROM frames_fts WHERE frames_fts MATCH ?",
                    "DELETE FROM frames WHERE id=1")
        verify_copy(folder, "fileindex.py", seed_files, "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ?",
                    "DELETE FROM chunks WHERE id=1", "DELETE FROM chunks_fts WHERE rowid=1")
    print("Encrypted history and file-index fixtures preserved search and deletion.")


if __name__ == "__main__":
    main()
