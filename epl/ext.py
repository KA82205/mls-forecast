"""Premier League snapshots from ESPN (and Polymarket market names), for the site.

The same reductions as the MLS snapshots (mls/ext.py), pointed at ESPN's Premier
League feed, saved under data/epl/ext/:

  espn_teams.json      id, abbreviation, names, colours, crest addresses
  crests.json          how well each crest shows on the site's dark panels (mls/crests.py)
  espn_standings.json  rank, record, points, any points deduction
  espn_events.json     the current season's schedule and results, with goals and cards
  espn_matches.json    per match: lineups, formation, season leaders
  polymarket.json      which Polymarket match markets exist, and the club codes they use

Shot-by-shot data for finished matches is handled by epl/espn.py.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import requests

from mls import crests as CR
from mls import ext as M
from mls import market as MK

from . import fetch as F
from .paths import CONFIG, EXT
from .teams import link

ESPN = "https://site.api.espn.com/apis/site/v2/sports/soccer/eng.1/"
ESPN_V2 = "https://site.api.espn.com/apis/v2/sports/soccer/eng.1/"
HEADERS = {"User-Agent": "mls-forecast (+https://github.com/KA82205/mls-forecast)", "Accept": "application/json"}
HORIZON_DAYS = 21
FAR_REFRESH_H = 72
DETAIL_DAYS = 10
LINEUP_DAYS = 8
MARKET_DAYS = 10
MARKET_RECHECK_H = 6
TOKENS_RECHECK_H = 1
WATCH_LIVE_MIN = 10
WATCH_MAX_MIN = 30
WATCH_AHEAD_H = 12


def get(url, params=None):
    import time
    for attempt in range(3):
        try:
            r = requests.get(url, params=params, headers=HEADERS, timeout=30)
            if r.status_code == 200:
                return r.json()
            if r.status_code in (400, 401, 403, 404):
                return None
        except (requests.RequestException, ValueError):
            pass
        time.sleep(1.5 * (attempt + 1))
    return None


def load(name, default=None):
    p = EXT / name
    try:
        return json.loads(p.read_text()) if p.exists() else default
    except json.JSONDecodeError:
        return default


def save(name, obj):
    p = EXT / name
    p.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(obj, indent=1, ensure_ascii=False, sort_keys=True) + "\n"
    if not p.exists() or p.read_text() != text:
        p.write_text(text)


# ------------------------------------------------------------ teams, table

def update_teams() -> list[dict]:
    d = get(ESPN + "teams", {"limit": 100})
    if not d:
        return load("espn_teams.json", [])
    out = M.compact_teams(d)
    save("espn_teams.json", out)
    return out


def compact_standings(d: dict) -> list[dict]:
    out = []
    for grp in d.get("children") or [d]:
        for e in (grp.get("standings") or {}).get("entries") or []:
            s = {x["name"]: x.get("value") for x in e.get("stats", [])}
            note = e.get("note") or {}
            out.append({"id": e["team"]["id"], "rank": int(s.get("rank") or 0),
                        "played": int(s.get("gamesPlayed") or 0), "wins": int(s.get("wins") or 0),
                        "draws": int(s.get("ties") or 0), "losses": int(s.get("losses") or 0),
                        "points": int(s.get("points") or 0), "gf": int(s.get("pointsFor") or 0),
                        "ga": int(s.get("pointsAgainst") or 0), "deduction": int(s.get("deductions") or 0),
                        "note": note.get("description")})
    return sorted(out, key=lambda r: r["rank"])


def update_standings() -> list[dict]:
    d = get(ESPN_V2 + "standings")
    if not d:
        return load("espn_standings.json", [])
    out = compact_standings(d)
    if out:
        save("espn_standings.json", out)
    return out


# ---------------------------------------------------------------- schedule

def season_info(league: dict) -> dict:
    se = league.get("season") or {}
    name = (se.get("displayName") or "").replace("English Premier League", "").strip() or str(se.get("year") or "")
    start = (se.get("startDate") or "")[:10]
    year = se.get("year")                    # the year the season starts: 2026 for 2026-27
    lbl = F.label(int(year)) if year else (F.season_of(datetime.fromisoformat(start).date()) if start else None)
    return {"year": year, "name": name, "label": lbl, "start": start, "end": (se.get("endDate") or "")[:10]}


def update_events(now: datetime | None = None) -> dict:
    """Every match day of the current season; finished days once, near days every run."""
    now = now or datetime.now(timezone.utc)
    cache = load("espn_events.json", {}) or {}
    sb = get(ESPN + "scoreboard")
    if not sb or not sb.get("leagues"):
        return cache or {"season": {}, "days": {}, "events": {}}
    league = sb["leagues"][0]
    info = season_info(league)
    days = M.calendar_days(league)
    if not days:
        return cache or {"season": info, "days": {}, "events": {}}
    old = cache.get("season") or {}
    if old.get("start") != info["start"] or old.get("year") != info["year"]:
        cache = {"season": info, "days": {}, "events": {}}
    cache.setdefault("days", {})
    cache.setdefault("events", {})
    cache["season"] = info
    recent = (now - timedelta(days=2)).strftime("%Y%m%d")
    horizon = (now + timedelta(days=HORIZON_DAYS)).strftime("%Y%m%d")
    stamp = now.isoformat(timespec="minutes")

    def age_h(day):
        f = cache["days"].get(day, {}).get("fetched")
        return (now - datetime.fromisoformat(f)).total_seconds() / 3600 if f else 1e9

    for day in days:
        known = cache["days"].get(day, {})
        if day < recent:
            if known.get("complete") or (known and age_h(day) < 12):
                continue
        elif day > horizon and known and age_h(day) < FAR_REFRESH_H:
            continue
        d = get(ESPN + "scoreboard", {"dates": day})
        if d is None:
            continue
        evs = [M.compact_event(e) for e in d.get("events", [])]
        for ev in evs:
            ev["round"] = "RS"
            ev["conference"] = ""
            cache["events"][ev["id"]] = ev
        cache["days"][day] = {"ids": sorted(ev["id"] for ev in evs), "fetched": stamp,
                              "complete": bool(evs) and all(ev["state"] == "post" for ev in evs)}
    listed = {i for d in cache["days"].values() for i in d["ids"]}
    cache["events"] = {i: ev for i, ev in cache["events"].items() if i in listed}
    old_cut = (now - timedelta(days=DETAIL_DAYS)).isoformat()
    for ev in cache["events"].values():
        if ev["date"] < old_cut:
            ev["details"] = []
    save("espn_events.json", cache)
    return cache


def update_matches(cache: dict, now: datetime | None = None) -> dict:
    """Lineups from each club's latest finished match, for clubs playing soon, and
    season leaders for the upcoming matches."""
    now = now or datetime.now(timezone.utc)
    store = load("espn_matches.json", {}) or {}
    events = sorted(cache.get("events", {}).values(), key=lambda e: e["date"])
    last_done = {}
    for ev in events:
        if ev["state"] == "post":
            last_done[ev["home"]["id"]] = ev["id"]
            last_done[ev["away"]["id"]] = ev["id"]
    soon = (now + timedelta(days=LINEUP_DAYS)).isoformat()
    upcoming = [ev for ev in events if ev["state"] != "post" and ev["date"] <= soon]
    playing = {s["id"] for ev in upcoming for s in (ev["home"], ev["away"])}
    wanted = {last_done[t] for t in playing if t in last_done} | {ev["id"] for ev in upcoming}
    for eid in sorted(wanted):
        ev = cache["events"][eid]
        if store.get(eid, {}).get("final") and ev["state"] == "post":
            continue
        sm = get(ESPN + "summary", {"event": eid})
        if sm:
            store[eid] = M.compact_summary(sm, ev["state"] == "post")
    store = {i: v for i, v in store.items() if i in wanted}
    save("espn_matches.json", store)
    return store


# ------------------------------------------------------------------ market

def market_cfg() -> dict:
    try:
        return json.loads((CONFIG / "market.json").read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def club_codes(cfg: dict, teams: list[dict], store: dict) -> dict:
    """ESPN abbreviation -> Polymarket club code, matched on club names
    (Polymarket's own list of Premier League clubs), so a promoted club needs no edit."""
    codes = dict(store.get("codes") or {})
    missing = [t for t in teams if t["abbr"] not in codes]
    if not missing:
        return codes
    pm = get(cfg["api"] + "teams", {"league": cfg.get("league", "epl"), "limit": 100})
    if not isinstance(pm, list):
        return codes
    by_name = {t.get("name"): t.get("abbreviation") for t in pm if t.get("name") and t.get("abbreviation")}
    linked = link([t["name"] for t in missing], list(by_name))
    for t in missing:
        if t["name"] in linked:
            codes[t["abbr"]] = by_name[linked[t["name"]]]
    return codes


def update_markets(cache: dict, teams: list[dict], now: datetime | None = None) -> dict:
    """Which Polymarket match markets exist for matches around today, and the
    identifiers their three result prices are published under (prices are read in
    the browser during a match, never stored)."""
    cfg = market_cfg()
    if not cfg.get("api"):
        return {}
    now = now or datetime.now(timezone.utc)
    store = load("polymarket.json", {}) or {}
    codes = club_codes(cfg, teams, store)
    cfgc = {**cfg, "codes": codes}
    seen = store.get("events", {})
    wanted, info_of = [], {}
    for ev in (cache.get("events") or {}).values():
        kick = datetime.fromisoformat(ev["date"].replace("Z", "+00:00"))
        if now - timedelta(days=1) <= kick <= now + timedelta(days=MARKET_DAYS):
            home, away = ev["home"].get("abbr"), ev["away"].get("abbr")
            slug = MK.match_slug(cfgc, ev["date"], home, away)
            if slug:
                wanted.append(slug)
                info_of[slug] = {"home": codes.get(home), "away": codes.get(away), "knockout": False}
    for slug in wanted:
        prev = seen.get(slug) or {}
        due = not prev.get("at") or now - datetime.fromisoformat(prev["at"]) >= timedelta(hours=MARKET_RECHECK_H)
        if not prev.get("ok"):
            if not due:
                continue
            ok = M.market_exists(cfg["api"], slug)
            if ok is None:
                continue
            prev = seen[slug] = {"ok": ok, "at": now.isoformat(timespec="seconds")}
            if not ok:
                continue
        toks = prev.get("tokens") or {}
        tried = prev.get("tried")
        if "result" not in toks and (not tried or now - datetime.fromisoformat(tried) >= timedelta(hours=TOKENS_RECHECK_H)):
            fresh = M.market_tokens(cfgc, slug, info_of[slug])
            seen[slug] = {**prev, "tokens": {**toks, **fresh}, "tried": now.isoformat(timespec="seconds")}
            if not seen[slug]["tokens"]:
                del seen[slug]["tokens"]
    keep = set(wanted) | {k for k, v in seen.items() if now - datetime.fromisoformat(v["at"]) < timedelta(days=45)}
    store = {"codes": dict(sorted(codes.items())), "events": {k: v for k, v in sorted(seen.items()) if k in keep}}
    save("polymarket.json", store)
    return store


def watch_wait(cache: dict | None = None, now: datetime | None = None) -> int | None:
    """Minutes until the next refresh while a match is on or near; None otherwise."""
    now = now or datetime.now(timezone.utc)
    cache = cache if cache is not None else (load("espn_events.json", {}) or {})
    nxt = None
    for ev in (cache.get("events") or {}).values():
        kick = datetime.fromisoformat(ev["date"].replace("Z", "+00:00"))
        if ev.get("state") == "in":
            return WATCH_LIVE_MIN
        if ev.get("state") == "pre":
            if now - timedelta(hours=4) <= kick <= now:
                return WATCH_LIVE_MIN
            if kick > now and (nxt is None or kick < nxt):
                nxt = kick
    if nxt is None or nxt - now > timedelta(hours=WATCH_AHEAD_H):
        return None
    left = (nxt - now).total_seconds() / 60
    return int(max(WATCH_LIVE_MIN, min(WATCH_MAX_MIN, left - 90)))


def snapshot() -> None:
    teams = update_teams()
    CR.update([u for t in teams for u in (t.get("logo"), t.get("logo_dark"))], EXT / "crests.json")
    update_standings()
    cache = update_events()
    update_matches(cache)
    update_markets(cache, teams)
