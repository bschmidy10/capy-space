"""Per-app and per-website screen history rules: how often to check and how long to keep.

Saved as lines of "Name | seconds | days" in the app_history_rules preference."""
from __future__ import annotations

import re

import history as historydb


def app_history_rules(cfg):
    """Per-app and per-website rules: name -> (seconds between checks or None, days to keep).

    Each entry is "Name | seconds | days". The seconds may be left blank to keep the usual check interval,
    so "Slack | | 7" only changes how long Slack is kept. A name that is a website ("slack.com") also
    matches snapshots of that site and its subdomains in any browser."""
    rules = {}
    for entry in cfg.get("app_history_rules") or []:
        match = re.fullmatch(r"([^|\r\n]{1,120})\|\s*([0-9]{0,2})\s*\|\s*([0-9]{1,4})", entry) if isinstance(entry, str) else None
        if not match or not match[1].strip() or not 1 <= int(match[3]) <= 3650:
            continue
        seconds = int(match[2]) if match[2] else None
        if seconds is not None and not 1 <= seconds <= 60:
            continue
        rules[match[1].strip().lower()] = (seconds, int(match[3]))
    return rules


def rule_site(name: str) -> str | None:
    """The website a rule names, when its name is a host such as "slack.com"."""
    return name if "." in name and historydb.site_key(name) == name else None


def history_rule_for(rules: dict, app: str, site: str | None):
    """The rule that applies to a snapshot: the most specific matching website first, then the app."""
    sites = [name for name in rules if rule_site(name) and historydb.site_matches(site, name)]
    if sites:
        name = max(sites, key=len)
        return name, rules[name]
    app = (app or "").lower()
    return (app, rules[app]) if app in rules else (None, None)


def history_rules_summary(cfg, limit: int = 3) -> str:
    """The rules that change how long something is kept, as "Slack 7 days, safari 90 days"."""
    named: dict[str, str] = {}
    for entry in cfg.get("app_history_rules") or []:
        name = entry.split("|", 1)[0].strip() if isinstance(entry, str) else ""
        named.setdefault(name.lower(), name)
    parts = [f"{named.get(name, name)} {days} day{'s' if days != 1 else ''}"
             for name, (_, days) in app_history_rules(cfg).items() if days != cfg.get("retention_days")]
    if len(parts) > limit:
        parts = parts[:limit] + [f"{len(parts) - limit} more"]
    return ", ".join(parts)
