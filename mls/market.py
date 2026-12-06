"""Prediction market links: which Polymarket market belongs to which match.

Polymarket names an MLS match market after the two clubs and the day it is played
(Eastern time), home side first: mls-ner-clb-2026-12-05. Inside it sit three yes/no
markets, one per result (mls-ner-clb-2026-12-05-ner, -draw, -clb), and in a knockout
game a "team to advance" market. The build keeps only the identifiers those prices
are published under; match pages read the prices in the browser during the match.
"""
from __future__ import annotations

import json
import unicodedata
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
    """Link and price identifiers for a market the fetcher has seen; None for one it has not."""
    seen = found.get(slug) or {} if slug else {}
    if not seen.get("ok"):
        return None
    out = {"provider": cfg.get("provider"), "url": (cfg.get("links") or {}).get("event", "").format(slug=slug)}
    if seen.get("tokens"):
        out["tokens"] = seen["tokens"]
    return out


def tokens_from(markets: list, slug: str, home_code: str, away_code: str) -> dict:
    """Price identifiers of the three result markets: {"home", "draw", "away"} -> the Yes token."""
    by_slug = {m.get("slug"): m for m in markets if isinstance(m, dict)}
    out = {}
    for key, suffix in (("home", home_code), ("draw", "draw"), ("away", away_code)):
        m = by_slug.get(f"{slug}-{suffix}")
        ids = json.loads(m["clobTokenIds"]) if m and m.get("clobTokenIds") else []
        if ids:
            out[key] = ids[0]
    return out if len(out) == 3 else {}


def _name(s: str | None) -> str:
    """A club name reduced for matching: no accents, case or punctuation."""
    plain = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()
    return "".join(c for c in plain.lower() if c.isalnum())


def advance_tokens(market: dict | None, home_name: str | None, away_name: str | None) -> dict:
    """Price identifiers of a "team to advance" market: {"home", "away"}, matched on the clubs' names."""
    if not market or not market.get("clobTokenIds") or not home_name or not away_name:
        return {}
    names, ids = json.loads(market.get("outcomes") or "[]"), json.loads(market["clobTokenIds"])
    pick = {_name(n): i for n, i in zip(names, ids)}
    h, a = _name(home_name), _name(away_name)
    return {"home": pick[h], "away": pick[a]} if h in pick and a in pick and h != a else {}
