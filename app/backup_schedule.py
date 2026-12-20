"""Opt-in daily backups. The schedule and passphrase stay in the device-protected profile."""
import json
import threading
import time

import backup

_lock = threading.RLock()


def _path(ctx):
    return ctx["DATA"] / "backup-schedule.bin"


def _load(ctx):
    p = _path(ctx)
    if p.is_symlink():
        raise ValueError("Invalid backup schedule file.")
    return json.loads(ctx["decrypt"](backup._bounded_read(p, 65536)))


def _save(ctx, values):
    backup._write_config(_path(ctx), ctx["encrypt"](json.dumps(values).encode()))


def configure(ctx, enabled, phrase, folder):
    check = backup._job_guard(ctx, folder)
    with _lock:
        check()
        if enabled is False:
            _path(ctx).unlink(missing_ok=True)
        elif enabled is True and isinstance(phrase, str) and 8 <= len(phrase) <= 1024:
            _save(ctx, {"passphrase": phrase, "folder": str(folder), "last": 0})
        else:
            raise ValueError("Choose a passphrase of 8 to 1024 characters.")
    return {"daily": enabled}


def tick(ctx, folder):
    if not _path(ctx).exists() or backup._lock.locked() or not ctx["grant_id"]():
        return
    with _lock:
        values = _load(ctx)
        if values["folder"] != str(folder) or time.time() - values["last"] < 86400:
            return
        selected = _path(ctx).stat().st_mtime_ns
        def cancelled():
            try:
                return _path(ctx).stat().st_mtime_ns != selected
            except OSError:
                return True
        def verified():
            with _lock:
                if not cancelled():
                    _save(ctx, dict(values, last=time.time()))
        backup.create(dict(ctx, cancelled=cancelled, verified=verified), values["passphrase"], str(folder))


def run(ctx, cfg, stop):
    while not stop.wait(300):
        if cfg.get("config_recovery_required"):
            continue
        try:
            tick(ctx, cfg.get("backup_folder") or backup.default_folder())
        except Exception:
            # No secrets or filenames in operational logs.
            if not backup._lock.locked():
                backup.JOB.update(state="error", error="Daily backup could not start. Review Backup & restore.")
