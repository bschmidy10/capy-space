"""Opt-in exchange over a user-selected local folder, including an existing sync client."""
import hashlib
import json
import os
import threading
from contextlib import closing
from pathlib import Path

import backup
import shieldpolicy
import snippets

_gate = threading.RLock()
MAGIC = b"Capy snippet library v1\n"
LIMIT = 8_000_000


def fingerprint(item):
    return hashlib.sha256(json.dumps(item, sort_keys=True).encode()).hexdigest()


def portable(item):
    row = snippets.check(item)
    row.pop("id", None)
    row.pop("enabled", None)
    return row


def encode(rows, phrase):
    raw = json.dumps(list(rows.values()), ensure_ascii=False).encode()
    if len(raw) > LIMIT-128:
        raise ValueError("The library is too large. Choose fewer snippets.")
    salt = os.urandom(16)
    with closing(backup.Gcm(backup.derive_key(phrase, salt))) as cipher:
        return MAGIC + salt + cipher.seal(raw, MAGIC)


def decode(data, phrase):
    if not data.startswith(MAGIC) or not len(MAGIC)+44 < len(data) <= LIMIT:
        raise ValueError("This is not a Capy snippet library.")
    offset = len(MAGIC)
    with closing(backup.Gcm(backup.derive_key(phrase, data[offset:offset+16]))) as cipher:
        payload = cipher.open(data[offset+16:], MAGIC)
    items = json.loads(payload)
    if not isinstance(items, list) or len(items) > snippets.MAX_SNIPPETS:
        raise ValueError("Invalid library size.")
    rows = {}
    for item in items:
        clean = portable(item)
        if clean["trigger"] in rows:
            raise ValueError("Duplicate trigger in shared library.")
        rows[clean["trigger"]] = clean
    return rows


def guard_for(grant_id):
    grant = grant_id()

    def guard():
        if grant is None or grant != grant_id():
            raise PermissionError("Unlock Capy Space to continue.")

    guard()
    return guard


def config_path(ctx):
    return ctx["DATA"] / "snippet-sync.bin"


def read_config(ctx):
    path = config_path(ctx)
    if not path.exists():
        return {}
    if path.is_symlink():
        raise ValueError("Unexpected link in library settings.")
    return json.loads(ctx["decrypt"](backup._bounded_read(path, 2_000_000)))


def configure(ctx, box, body, check):
    folder = Path(str(body.get("folder", ""))).expanduser()
    if not folder.is_absolute() or folder.is_symlink() or not folder.is_dir():
        raise ValueError("Choose an existing local sync directory using its full path.")
    folder = folder.resolve()
    if folder.is_relative_to(ctx["DATA"].resolve()):
        raise ValueError("Choose a folder outside Capy’s data directory.")
    phrase = body.get("phrase")
    if not isinstance(phrase, str) or not 12 <= len(phrase) <= 1024:
        raise ValueError("Choose a library passphrase of at least 12 characters.")
    mode = body.get("mode")
    selected = body.get("selected")
    if mode not in ("publish", "receive", "both") or not isinstance(selected, list):
        raise ValueError("Choose a sync mode.")
    ids = {row["id"] for row in box.load()["snippets"]}
    if any(not isinstance(i, str) or i not in ids for i in selected):
        raise ValueError("Review your selection again.")
    groups = [] if mode == "receive" else body.get("groups", [])
    available = {s["group"]["name"] for s in box.load()["snippets"] if s.get("group")}
    if not isinstance(groups, list) or any(not isinstance(g, str) or g not in available for g in groups):
        raise ValueError("Review your group selection again.")
    if not selected and not groups and mode == "publish":
        raise ValueError("Select snippets to publish.")
    previous = read_config(ctx)
    base = previous.get("base", {}) if previous.get("folder") == str(folder) else {}
    cfg = dict(folder=str(folder), phrase=phrase, mode=mode, selected=[] if mode == "receive" else selected,
               groups=sorted(set(groups)),
               report_id=previous.get("report_id") if previous.get("folder") == str(folder) else None,
               auto=body.get("auto") is True, base=base)
    return exchange(ctx, box, cfg, check)


def exchange(ctx, box, cfg, check):
    if not cfg:
        raise ValueError("Connect a library first.")
    folder = Path(cfg["folder"])
    if folder.resolve() != folder or not folder.is_dir():
        raise ValueError("Reconnect the selected folder.")
    file = folder / "Capy-Snippets.capy"
    if file.is_symlink() or (file.exists() and not file.is_file()):
        raise ValueError("Use a regular library file.")
    check()
    original = backup._bounded_read(file, LIMIT) if file.exists() else None
    if not original and (cfg["mode"] == "receive" or cfg["base"]):
        raise ValueError("Wait for the existing library to finish syncing.")
    remote = {} if original is None else decode(original, cfg["phrase"])
    selected = set(cfg["selected"])
    base = cfg["base"]
    counts = {"received": 0, "published": 0, "conflicts": 0}
    with snippets._lock:
        state = json.loads(json.dumps(box.load()))
        current = {s["trigger"]: s for s in state["snippets"]}
        groups = set(cfg.get("groups", []))
        outgoing = {t for t, s in current.items() if cfg["mode"] != "receive" and
                    (s["id"] in selected or s.get("group", {}).get("name") in groups)}
        for trigger in sorted(set(remote) | outgoing):
            mine = current.get(trigger)
            theirs = remote.get(trigger)
            if not mine and cfg["mode"] != "publish":
                if trigger in base or len(current) >= snippets.MAX_SNIPPETS:
                    counts["conflicts"] += 1
                    continue
                import uuid
                clean = dict(theirs, enabled=False, id=uuid.uuid4().hex[:12])
                state["snippets"].append(clean)
                current[trigger] = clean
                if cfg["mode"] == "both":
                    selected.add(clean["id"])
                counts["received"] += 1
                base[trigger] = fingerprint(theirs)
            elif mine:
                item = portable(mine)
                here = fingerprint(item)
                there = fingerprint(theirs) if theirs else None
                last = base.get(trigger)
                if here == there:
                    base[trigger] = here
                elif trigger in outgoing and there == last:
                    if len(remote) >= snippets.MAX_SNIPPETS and not theirs:
                        raise ValueError("The shared library is full.")
                    remote[trigger] = item
                    base[trigger] = here
                    counts["published"] += 1
                elif theirs and last == here and cfg["mode"] != "publish" and (trigger in outgoing or cfg["mode"] == "receive"):
                    box.archive(state, mine)
                    old_id = mine["id"]
                    mine.clear()
                    mine.update(theirs, enabled=False, id=old_id)
                    counts["received"] += 1
                    base[trigger] = str(there)
                else:
                    counts["conflicts"] += 1
        cfg["selected"] = sorted(selected)
        if not cfg.get("report_id"):
            cfg["report_id"] = os.urandom(16).hex()
        cfg["counts"] = counts
        outgoing_data = encode(remote, cfg["phrase"]) if counts["published"] else None
        protected = ctx["encrypt"](json.dumps(cfg).encode())
        check()
        if file.is_symlink() or (backup._bounded_read(file, LIMIT) if file.exists() else None) != original:
            raise ValueError("Another device changed the library. Retry.")
        if outgoing_data:
            backup._write_config(file, outgoing_data)
        if counts["received"]:
            box._write(state)
        backup._write_config(config_path(ctx), protected)
    return counts


REPORT = b"Capy shared totals v1\n"


def totals(box, cfg, action, check):
    """A manual snapshot. Only count templates that still match this library."""
    if not cfg or not cfg.get("report_id"):
        raise ValueError("Sync the library once before viewing reports.")
    folder = Path(cfg["folder"])
    library = folder / "Capy-Snippets.capy"
    path = folder / "Capy-Usage.capy"
    if folder.resolve() != folder or library.is_symlink() or not library.is_file() or path.is_symlink():
        raise ValueError("Reconnect the library folder.")
    if path.exists() and not path.is_file():
        raise ValueError("Use a regular report file.")
    check()
    remote = decode(backup._bounded_read(library, LIMIT), cfg["phrase"])
    original = backup._bounded_read(path, 262144) if path.exists() else None
    reports = {}
    if original is not None:
        if not original.startswith(REPORT) or len(original) < len(REPORT) + 46:
            raise ValueError("Invalid usage report.")
        offset = len(REPORT)
        with closing(backup.Gcm(backup.derive_key(cfg["phrase"], original[offset:offset+16]))) as cipher:
            reports = json.loads(cipher.open(original[offset+16:], REPORT))
        if (not isinstance(reports, dict) or len(reports) > 1000 or any(
                len(k) != 32 or not isinstance(pair, list) or len(pair) != 2
                or any(type(n) is not int or not 0 <= n < 2**53 for n in pair) for k, pair in reports.items())):
            raise ValueError("Invalid usage report.")
    device = cfg["report_id"]
    if action != "totals":
        if cfg["mode"] == "receive":
            raise ValueError("Receive-only devices cannot write reports.")
        if action == "share-totals":
            if device not in reports and len(reports) == 1000:
                raise ValueError("The team report is full.")
            with snippets._lock:
                state = box.load()
                usage = box._usage(state)
                pairs = [usage[s["id"]] for s in state["snippets"] if s["id"] in usage
                         and s["trigger"] in cfg["base"] and portable(s) == remote.get(s["trigger"])]
            reports[device] = [sum(p[i] for p in pairs) for i in range(2)]
        elif action == "remove-totals":
            reports.pop(device, None)
        else:
            raise ValueError("Choose a report action.")
        salt = os.urandom(16)
        with closing(backup.Gcm(backup.derive_key(cfg["phrase"], salt))) as cipher:
            data = REPORT + salt + cipher.seal(json.dumps(reports).encode(), REPORT)
        check()
        if (folder.resolve() != folder or path.is_symlink()
                or (backup._bounded_read(path, 262144) if path.exists() else None) != original):
            raise ValueError("The team report changed. Refresh and try again.")
        backup._write_config(path, data)
    check()
    return dict(devices=len(reports), shared=device in reports,
                expansions=sum(p[0] for p in reports.values()), characters=sum(p[1] for p in reports.values()))


def handle(ctx, box, body):
    check = guard_for(ctx["grant_id"])
    with _gate:
        action = body.get("action")
        if action == "disconnect":
            check()
            config_path(ctx).unlink(missing_ok=True)
            return {"connected": False}
        if action == "status":
            cfg = read_config(ctx)
            return dict(connected=bool(cfg), **{k: cfg[k] for k in ("auto","mode","folder","selected","groups","counts") if k in cfg})
        with shieldpolicy.unprotected_operation(check):
            if action == "connect":
                return configure(ctx, box, body, check)
            if action in ("totals", "share-totals", "remove-totals"):
                return totals(box, read_config(ctx), action, check)
            if action == "sync":
                return exchange(ctx, box, read_config(ctx), check)
        raise ValueError("Unknown library action.")


def run(ctx, stop):
    import snippetroutes
    while not stop.wait(300):
        try:
            with _gate:
                if config_path(ctx).exists() and ctx["grant_id"]() and read_config(ctx).get("auto"):
                    handle(ctx, snippetroutes.store(ctx["DATA"]), {"action": "sync"})
        except Exception:
            # Never log private filenames or library contents. The manual action reports a retryable error.
            continue
