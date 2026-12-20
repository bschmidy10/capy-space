"""Optional workspace metadata in the existing encrypted config record.

Older readers ignore this field. It never goes into settings, even on an older version.
Keep the native archive's 8 MiB metadata bound and cap expansion before parsing.
"""
import base64
import json
import os
from pathlib import Path
import re
import zlib

import chatarchive
import projects
import recipes
import snippets

MAX_RAW = 64 * 1024**2
MAX_PACKED = 5 * 1024**2
STORES = ("projects.dat", "promises.dat", "recipes.bin", snippets.FILE)


def target(root, name):
    if name in STORES:
        path = root / name
    elif re.fullmatch(r"[a-f0-9]{32}\.chat", name):
        path = chatarchive._path(root, name[:-5])
    else:
        raise ValueError("Invalid backup item.")
    if path.is_symlink() or path.parent.is_symlink() or path.resolve() != root.resolve() / path.relative_to(root):
        raise ValueError("Backups cannot use redirected workspace files.")
    return path


def pack(ctx, read, check):
    root = Path(ctx["DATA"])
    items = {}
    total = 0
    folder = root / "saved-chats"
    if folder.is_symlink():
        raise ValueError("Backups cannot use redirected chats.")
    for name in [*STORES, *(p.name for p in folder.glob("*.chat"))]:
        check()
        path = target(root, name)
        if not path.exists():
            continue
        data = read(path, min(MAX_RAW - total, 16 * 1024**2))
        if name.endswith(".dat"):
            data = base64.b64decode(data, validate=True)
        if name != snippets.FILE:
            data = ctx["decrypt"](data)
        total += len(data)
        if total > MAX_RAW:
            raise ValueError("Workspace exceeds the backup limit of 64 MB.")
        items[name] = json.loads(data)
    if not items:
        return {}
    raw = json.dumps(items, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    packed = zlib.compress(raw)
    if len(raw) > MAX_RAW or len(packed) > MAX_PACKED:
        raise ValueError("Workspace exceeds 64 MB or 5 MB compressed. No backup was written.")
    return {"workspace_v1": base64.b64encode(packed).decode("ascii")}


def unpack(meta):
    if "workspace_v1" not in meta:
        return {}
    packed = base64.b64decode(meta["workspace_v1"], validate=True)
    if len(packed) > MAX_PACKED:
        raise ValueError("Oversized workspace.")
    reader = zlib.decompressobj()
    raw = reader.decompress(packed, MAX_RAW + 1)
    if len(raw) > MAX_RAW or not reader.eof or reader.unused_data:
        raise ValueError("Invalid workspace.")
    items = json.loads(raw)
    if not isinstance(items, dict) or len(items) > chatarchive.MAX_ARCHIVES + len(STORES):
        raise ValueError("Invalid workspace contents.")
    for name, value in items.items():
        if name == "projects.dat":
            for project in value["projects"]:
                projects.clean_name(project["name"])
                if not projects._PID.fullmatch(project["id"]):
                    raise ValueError("Invalid project.")
                for link in project["items"]:
                    projects.clean_ref(link["kind"], link["ref"])
                    if not projects._PID.fullmatch(link["id"]):
                        raise ValueError("Invalid project item.")
        elif name == "promises.dat":
            if not isinstance(value["items"], list) or any(not re.fullmatch("[a-f0-9]{12}", i["id"]) for i in value["items"]):
                raise ValueError("Invalid promises.")
        elif name == snippets.FILE:
            items[name] = snippets._clean_state(value)
        elif name == "recipes.bin":
            if not isinstance(value, list) or len(value) > recipes.MAX_RECIPES:
                raise ValueError("Invalid recipes.")
            for recipe in value:
                if not re.fullmatch("[a-f0-9]{16}", recipe["id"]) or not isinstance(recipe["steps"], list):
                    raise ValueError("Invalid recipe.")
        elif re.fullmatch(r"[a-f0-9]{32}\.chat", name):
            chatarchive._clean_messages(value["messages"])
            chatarchive._title(value["title"])
        else:
            raise ValueError("Unknown workspace item.")
    return items


def publish(ctx, items, stage, created, db, check):
    """Only fill absent stores and chats. Existing files always win. Caller rolls back on failure."""
    root = Path(ctx["DATA"])
    added = skipped = 0
    for index, (name, value) in enumerate(items.items()):
        check()
        path = target(root, name)
        if path.exists():
            skipped += 1
            continue
        if name == "projects.dat":
            # Numeric IDs belong to the old database. Relink by timestamp or omit the nonportable reference.
            for project in value["projects"]:
                keep = []
                for link in project["items"]:
                    if link["kind"] in ("clip", "file"):
                        skipped += 1
                        continue
                    if link["kind"] == "moment":
                        rows = db.execute("SELECT id FROM frames WHERE ts=? LIMIT 2", (link["ref"]["ts"],)).fetchall()
                        if len(rows) != 1:
                            skipped += 1
                            continue
                        link["ref"]["id"] = rows[0][0]
                    keep.append(link)
                project["items"] = keep
        data = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if name != snippets.FILE:
            data = ctx["encrypt"](data)
        if name.endswith(".dat"):
            data = base64.b64encode(data)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        source = stage / f"item-{index}"
        source.write_bytes(data)
        check()
        os.link(source, target(root, name))
        created.append(path)
        added += 1
    return added, skipped
