"""Opt-in, deterministic activity from completed image jobs and followed games."""
from __future__ import annotations

from datetime import datetime
import json
import logging
import sys
import threading
import time

_log = logging.getLogger(__name__)


def allowed(cfg, now=None):
    hour = (now or datetime.now()).hour
    return not cfg.get("config_recovery_required") and not cfg.get("dnd") and (not cfg.get("activity_quiet_hours", True) or 7 <= hour < 22)


def announce(kind):
    # Only fixed event names cross into the native app. No filenames, prompts, teams, or scores.
    if sys.platform == "darwin":
        import hubmac
        return hubmac.notify_activity(kind)
    return False


def watch(cfg, stop, data):
    import scorefeed

    since = time.time()
    next_scores = 0.0
    sent_images = set()
    state = data / "game-notifications.json"
    try:
        sent_games = dict(json.loads(state.read_text(encoding="utf-8")))
    except (OSError, TypeError, ValueError):
        sent_games = {}
    while not stop.wait(5 if cfg.get("activity_images") or cfg.get("activity_games") else 30):
        if not allowed(cfg):
            continue
        try:
            now = time.time()
            if cfg.get("activity_images"):
                import imagegen
                for job in imagegen.completed_jobs():
                    jid = job["id"]
                    if (jid not in sent_images and since <= job["finished_at"] <= now
                            and now - job["finished_at"] <= 3600 and allowed(cfg)
                            and cfg.get("activity_images") and announce("image-ready")):
                        sent_images.add(jid)
            following = frozenset(cfg.get("activity_games") or [])
            if not following or now < next_scores:
                continue
            next_scores = now + 60
            status = scorefeed.snapshot()
            for game in status["games"]:
                key = f"{game['league']}:{game['id']}"
                if (key in following and key not in sent_games and game.get("completed") is True
                        and not game.get("stale") and scorefeed.final_outcome(game, game["league"]) in ("home", "away", "tie")
                        and since - 3600 < game["fetched_at"] <= now and now - game["fetched_at"] < 20 * 60):
                    if key not in (cfg.get("activity_games") or []) or not allowed(cfg) or not announce("score-final"):
                        continue
                    sent_games[key] = now
                    pending = state.with_suffix(".tmp")
                    sent_games = {game_id: delivered for game_id, delivered in sent_games.items()
                                  if isinstance(delivered, (int, float)) and now - delivered < 7 * 24 * 3600}
                    pending.write_text(json.dumps(sent_games), encoding="utf-8")
                    pending.replace(state)
        except (OSError, ValueError, KeyError, TypeError):
            _log.info("Activity checks will retry.")
