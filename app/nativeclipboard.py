"""Clipboard DLL bridge. SQL and encryption execute on the transaction owner's thread."""
import ctypes
from functools import lru_cache
import os
from pathlib import Path

_DLL = Path(__file__).resolve().parent.parent / "bin" / "capy_clipboard.dll"
KINDS = {"text": 1, "rich": 2, "files": 3, "image": 4}
FIND, REFRESH, INSERT, PAYLOAD, OVER_BUDGET, PRUNE, EXPIRE, DELETE, CLEAR_UNPINNED, CLEAR_ALL = range(1, 11)


PIN_STATE, SET_PIN = 11, 12


class _Reply(ctypes.Structure):
    _fields_ = [("number", ctypes.c_int64), ("found", ctypes.c_uint32), ("changed", ctypes.c_uint32)]


_Execute = ctypes.CFUNCTYPE(ctypes.c_uint32, ctypes.py_object, ctypes.c_uint32, ctypes.c_int64, ctypes.POINTER(_Reply))


def _dispatch(execute, op, cid, output):
    # One synchronous callback for all calls. Its per-call context owns the connection and errors.
    return execute(op, cid, output)


class Api:
    def __init__(self, path):
        # Use only the application-local DLL and its directory/System32 for dependencies.
        self._dispatch = _Execute(_dispatch)
        self.dll = ctypes.CDLL(str(path), winmode=0x100 | 0x800)
        ptr, size, data, u32 = ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_uint32

        def bind(symbol, args, result=u32):
            fn = getattr(self.dll, "capy_clip_" + symbol + "_v1")
            fn.argtypes, fn.restype = args, result
            return fn

        if bind("abi", ())() != 1:
            raise OSError("Incompatible clipboard storage ABI.")
        self._prepare = bind("prepare", (u32, u32, data, size, data, size, ptr, size, ctypes.POINTER(size), ptr))
        self._record = bind("record", (u32, _Execute, ctypes.py_object, ctypes.POINTER(_Reply)))
        sql = bind("sql", (u32, ctypes.POINTER(size)), ptr)
        self.sql = {}
        for op in range(FIND, SET_PIN + 1):
            length = size()
            address = sql(op, ctypes.byref(length))
            if not address and op == PIN_STATE:
                break  # Earlier v1 writer DLLs have the original ten statements.
            if not address or not 0 < length.value <= 4096:
                raise OSError("Invalid clipboard storage statement.")
            self.sql[op] = ctypes.string_at(address, length.value).decode("ascii")

    def prepare(self, kind, text, payload, *, file_label=False):
        encoded = text.encode("utf-8")
        raw = payload or b""
        label = ctypes.create_string_buffer(len(raw)) if file_label and kind == "files" and raw else None
        capacity = ctypes.sizeof(label) if label is not None else 0
        written = ctypes.c_size_t()
        digest = (ctypes.c_ubyte * 32)()
        status = self._prepare(KINDS[kind], int(file_label), encoded, len(encoded), raw, len(raw),
                               label, capacity, ctypes.byref(written), digest)
        if status == 2 and file_label and kind == "files":
            return None  # Delegate unusual legacy JSON to the exact Python decoder.
        if status != 0 or written.value > capacity:
            raise ValueError("Invalid clipboard storage input.")
        if label is not None:
            text = ctypes.string_at(label, written.value).decode("utf-8")
        return text, bytes(digest)

    def record(self, c, kind, text, payload, ts, app, title, digest, lookup, protect, budgets):
        """Caller holds clipprivacy.writer + BEGIN IMMEDIATE. Never reopen the database by path."""
        if not c.in_transaction:
            raise RuntimeError("Clipboard write requires a transaction.")
        errors = []
        sql = self.sql

        def execute(op, cid, output):
            try:
                result = output.contents
                if op == FIND:
                    row = c.execute(sql[op], (app, title, digest)).fetchone()
                    if row is not None:
                        result.number, result.found, result.changed = row[0], 1, row[1]
                elif op == REFRESH:
                    c.execute(sql[op], (ts, title, lookup, app, cid))
                elif op == INSERT:
                    result.number = c.execute(sql[op], (ts, app, title, text, kind, digest, lookup)).lastrowid
                elif op == PAYLOAD:
                    c.execute(sql[op], (cid, protect(payload)))
                elif op == OVER_BUDGET:
                    result.number = c.execute(sql[op], budgets).fetchone()[0]
                elif op == PRUNE:
                    c.execute(sql[op], budgets)
                    result.number = c.execute("SELECT changes()").fetchone()[0]
                else:
                    raise RuntimeError("Unexpected clipboard write operation.")
                return 0
            except BaseException as exc:
                # Exceptions cannot unwind through ctypes. Stop the plan and rethrow inside
                # the original privacy writer so a partly inserted clip is rolled back.
                errors.append(exc)
                return 1

        outcome = _Reply()
        status = self._record(int(payload is not None), self._dispatch, execute, ctypes.byref(outcome))
        if errors:
            raise errors[0]
        if status or not outcome.found:
            raise OSError("Clipboard write did not complete.")
        return outcome.number, bool(outcome.changed)


@lru_cache(maxsize=2)
def _load(path):
    # Stage changes take effect when the process starts. A present but broken DLL must fail closed.
    try:
        path.stat()
    except FileNotFoundError:
        return None
    return Api(path)


def installed():
    if os.name != "nt":
        return None
    return _load(_DLL)
