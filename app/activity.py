"""Fixed-name macOS activity notifications (promises found, recap ready), muted by Do not disturb and quiet hours."""
from __future__ import annotations

from datetime import datetime
import logging
import sys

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
