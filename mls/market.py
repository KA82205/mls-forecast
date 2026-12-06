"""Prediction market links: which Polymarket market belongs to which match.

Polymarket names an MLS match market after the two clubs and the day it is played
(Eastern time), home side first: mls-ner-clb-2026-12-05. The site only links to
markets and shows Polymarket's own embed; it never copies prices.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config" / "market.json"
EASTERN = ZoneInfo("America/New_York")


def config() -> dict:
    try:
        return json.loads(CONFIG.read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def eastern_day(iso: str) -> str:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(EASTERN).strftime("%Y-%m-%d")


def match_slug(cfg: dict, kickoff_iso: str, home: str, away: str) -> str | None:
    """The market's name for a match, from the clubs' site abbreviations; None if a club has no code."""
    codes = cfg.get("codes") or {}
    if home not in codes or away not in codes or not cfg.get("event_slug"):
        return None
    return cfg["event_slug"].format(home=codes[home], away=codes[away], date=eastern_day(kickoff_iso))


def cup_slug(cfg: dict, season_year) -> str | None:
    return cfg["cup_slug"].format(season=season_year) if cfg.get("cup_slug") and season_year else None


def links(cfg: dict, found: dict, slug: str | None) -> dict | None:
    """Link and embed for a market the fetcher has seen; None for one it has not."""
    if not slug or not (found.get(slug) or {}).get("ok"):
        return None
    tpl = cfg.get("links") or {}
    out = {"provider": cfg.get("provider"), "url": tpl.get("event", "").format(slug=slug)}
    if tpl.get("embed"):
        out["embed"] = tpl["embed"].format(slug=slug)
    return out
