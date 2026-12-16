"""External snapshots: schedule, results, seeds, team marks and lineups from ESPN.

Everything is reduced to the facts the site needs (no headlines, articles or
commentary text) and saved under data/ext/, so the site build runs offline.

  espn_teams.json      id, abbreviation, names, colours, logo addresses
  crests.json          how well each crest shows on the site's dark panels (mls/crests.py)
  espn_standings.json  conference, rank, record, points
  espn_events.json     the current season's schedule and results (every match day
                       ESPN lists), with goals and cards for recent matches
  espn_matches.json    per match: lineups, formation, season leaders

  polymarket.json      which Polymarket match markets exist (names only, no prices)
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from . import crests as CR
from . import market as MK

ESPN = "https://site.api.espn.com/apis/site/v2/sports/soccer/usa.1/"
ESPN_V2 = "https://site.api.espn.com/apis/v2/sports/soccer/usa.1/"
ROOT = Path(__file__).resolve().parent.parent
EXT_DIR = ROOT / "data" / "ext"
HEADERS = {"User-Agent": "mls-forecast (+https://github.com/KA82205/mls-forecast)",
           "Accept": "application/json"}
HORIZON_DAYS = 21       # match days this close are refreshed on every run
DETAIL_DAYS = 10        # goals and cards are kept for matches this recent
FAR_REFRESH_H = 72      # further-off match days are re-checked this often
LINEUP_DAYS = 8         # lineups and leaders are fetched for matches this close
MARKET_DAYS = 10        # markets are looked up for matches this close
MARKET_RECHECK_H = 6    # a market not found yet is looked for again after this long
TOKENS_RECHECK_H = 1    # price identifiers not found yet are looked for again after this long
WATCH_LIVE_MIN = 10     # minutes between runs while a match is on or about to start
WATCH_MAX_MIN = 30      # longest wait between runs while a match is coming up
WATCH_AHEAD_H = 12      # runs keep going while a kickoff is this close


def get(url: str, params: dict | None = None):
    """GET JSON with a few retries; returns None if the feed is unavailable."""
    for attempt in range(3):
        try:
            r = requests.get(url, params=params, headers=HEADERS, timeout=30)
            if r.status_code == 200:
                return r.json()
            if r.status_code in (400, 401, 403, 404):
                return None
        except Exception:
            pass
        time.sleep(1.5 * (attempt + 1))
    return None


def load(name: str, default=None):
    p = EXT_DIR / name
    if p.exists():
        try:
            return json.loads(p.read_text())
        except json.JSONDecodeError:
            return default
    return default


def save(name: str, obj) -> None:
    path = EXT_DIR / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=1, ensure_ascii=False, sort_keys=True) + "\n")


# ---------------------------------------------------------------- teams, seeds

def compact_teams(d: dict) -> list[dict]:
    out = []
    for item in d["sports"][0]["leagues"][0]["teams"]:
        t = item["team"]
        logos = {tuple(l.get("rel", [])): l["href"] for l in t.get("logos", [])}
        out.append({
            "id": t["id"], "abbr": t["abbreviation"], "name": t["displayName"],
            "short": t.get("shortDisplayName") or t["displayName"],
            "color": t.get("color"), "alt": t.get("alternateColor"),
            "logo": logos.get(("full", "default")) or t.get("logo"),
            "logo_dark": logos.get(("full", "dark")),
        })
    return sorted(out, key=lambda t: t["name"])


def update_teams() -> list[dict]:
    d = get(ESPN + "teams", {"limit": 100})
    if not d:
        return load("espn_teams.json", [])
    out = compact_teams(d)
    save("espn_teams.json", out)
    return out


def conference_name(name: str) -> str:
    """ESPN's group name -> the short name used in config/league.json ("East")."""
    try:
        rules = json.loads((ROOT / "config" / "league.json").read_text()).get("conferences", {})
    except (OSError, json.JSONDecodeError):
        rules = {}
    low = (name or "").lower()
    for short, pattern in rules.items():
        if pattern in low:
            return short
    return name or ""


def compact_standings(d: dict) -> list[dict]:
    out = []
    groups = d.get("children") or [d]
    for conf in groups:
        cname = conference_name(conf.get("name", ""))
        for e in conf["standings"]["entries"]:
            s = {x["name"]: x.get("value") for x in e.get("stats", [])}
            out.append({"id": e["team"]["id"], "conference": cname, "rank": int(s.get("rank") or 0),
                        "played": int(s.get("gamesPlayed") or 0), "wins": int(s.get("wins") or 0),
                        "draws": int(s.get("ties") or 0), "losses": int(s.get("losses") or 0),
                        "points": int(s.get("points") or 0), "gf": int(s.get("pointsFor") or 0),
                        "ga": int(s.get("pointsAgainst") or 0)})
    return sorted(out, key=lambda r: (r["conference"], r["rank"]))


def update_standings() -> list[dict]:
    d = get(ESPN_V2 + "standings")
    if not d:
        return load("espn_standings.json", [])
    out = compact_standings(d)
    save("espn_standings.json", out)
    return out


# ------------------------------------------------------------------- schedule

def parse_round(slug: str, note: str = "") -> tuple[str, str]:
    """('East'|'West'|'', 'WC'|'R1'|'SF'|'CF'|'Final'|'RS') from ESPN's season slug."""
    s = ((slug or "") + " " + (note or "")).lower().replace("-", " ")
    conf = "East" if "eastern" in s else "West" if "western" in s else ""
    if "wild" in s:
        rnd = "WC"
    elif "quarter" in s:
        rnd = "QF"
    elif "round one" in s:
        rnd = "R1"
    elif "semifinal" in s:
        rnd = "SF"
    elif "final" in s:
        rnd = "CF" if conf else "Final"
    elif "mls cup" in s and "playoff" not in s:
        rnd = "Final"
    elif "playoff" in s:
        rnd = "PO"
    else:
        rnd = "RS"
    return conf, rnd


def compact_detail(d: dict) -> dict:
    ath = (d.get("athletesInvolved") or [{}])[0]
    kind = ("own_goal" if d.get("ownGoal") else "pen_goal" if d.get("penaltyKick") and d.get("scoringPlay")
            else "goal" if d.get("scoringPlay") else "red" if d.get("redCard")
            else "yellow" if d.get("yellowCard") else "other")
    return {"min": (d.get("clock") or {}).get("displayValue"), "sec": (d.get("clock") or {}).get("value"),
            "kind": kind, "team": (d.get("team") or {}).get("id"), "shootout": bool(d.get("shootout")),
            "player": ath.get("shortName") or ath.get("displayName"), "player_id": ath.get("id")}


def compact_event(e: dict) -> dict:
    c = e["competitions"][0]
    st = e["status"]
    state = st["type"]["state"]
    conf, rnd = parse_round(e.get("season", {}).get("slug", ""), c.get("altGameNote", ""))

    def side(t):
        return {"id": t["team"]["id"], "abbr": t["team"].get("abbreviation"),
                "score": int(t["score"]) if state != "pre" and str(t.get("score", "")).isdigit() else None,
                "pens": t.get("shootoutScore"), "winner": bool(t.get("winner")),
                "advance": t.get("advance")}

    comp = {t["homeAway"]: t for t in c["competitors"]}
    notes = c.get("notes") or []
    return {
        "id": e["id"], "date": e["date"], "conference": conf, "round": rnd,
        "state": state, "status": st["type"]["name"], "clock": st.get("displayClock"),
        "period": st.get("period"),
        "venue": (c.get("venue") or {}).get("fullName"),
        "city": venue_city((c.get("venue") or {}).get("fullName"),
                           ((c.get("venue") or {}).get("address") or {}).get("city")),
        "home": side(comp["home"]), "away": side(comp["away"]),
        "series_note": notes[0].get("headline") if notes else None,
        "details": [x for x in (compact_detail(d) for d in c.get("details") or [])
                    if x["kind"] != "other" and not x["shootout"]],
    }


# The feed lists some grounds with the stadium's name where the city should be.
CITY_FIX = {"Toyota Stadium": "Frisco, Texas"}


def venue_city(venue: str | None, city: str | None) -> str | None:
    """The city a venue is in; None when the feed only repeats the venue's name."""
    if city and venue and city.strip().casefold() == venue.strip().casefold():
        return CITY_FIX.get(venue.strip())
    return city


def season_info(league: dict) -> dict:
    se = league.get("season") or {}
    name = re.sub(r"\s*\bMLS\b\s*", " ", se.get("displayName") or "").strip() or str(se.get("year") or "")
    return {"year": se.get("year"), "name": name,
            "start": (se.get("startDate") or "")[:10], "end": (se.get("endDate") or "")[:10]}


def calendar_days(league: dict) -> list[str]:
    days = set()
    for d in league.get("calendar") or []:
        v = d if isinstance(d, str) else (d.get("startDate") or d.get("value") or "")
        if v:
            days.add(v[:10].replace("-", ""))
    return sorted(days)


def update_events(now: datetime | None = None) -> dict:
    """Keep every match day of the current season.

    Finished days are fetched once; days around today on every run; days further
    ahead every few days (schedules move). A new season starts a new cache.
    """
    now = now or datetime.now(timezone.utc)
    cache = load("espn_events.json", {}) or {}
    sb = get(ESPN + "scoreboard")
    if not sb or not sb.get("leagues"):
        return cache or {"season": {}, "days": {}, "events": {}}
    league = sb["leagues"][0]
    info = season_info(league)
    days = calendar_days(league)
    if not days:      # no calendar: keep what we have rather than lose the season
        return cache or {"season": info, "days": {}, "events": {}}
    old = cache.get("season") or {}
    if old.get("start") != info["start"] or old.get("year") != info["year"]:
        cache = {"season": info, "days": {}, "events": {}}       # a new season (or the first run)
    cache.setdefault("days", {})
    cache.setdefault("events", {})
    cache["season"] = info
    today = now.strftime("%Y%m%d")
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
        evs = [compact_event(e) for e in d.get("events", [])]
        for ev in evs:
            cache["events"][ev["id"]] = ev
        cache["days"][day] = {"ids": sorted(ev["id"] for ev in evs), "fetched": stamp,
                              "complete": bool(evs) and all(ev["state"] == "post" for ev in evs)}
    listed = {i for d in cache["days"].values() for i in d["ids"]}
    cache["events"] = {i: ev for i, ev in cache["events"].items() if i in listed}
    old = (now - timedelta(days=DETAIL_DAYS)).isoformat()
    for ev in cache["events"].values():
        if ev["date"] < old:
            ev["details"] = []
    save("espn_events.json", cache)
    return cache


# -------------------------------------------------------------------- lineups

def _flag(x) -> bool:
    return bool(x.get("didSub", True)) if isinstance(x, dict) else bool(x)


def compact_roster(r: dict) -> dict | None:
    if not r.get("roster"):
        return None
    players = []
    for p in r["roster"]:
        a = p.get("athlete", {})
        players.append({"id": a.get("id"), "n": p.get("jersey"), "name": a.get("displayName"),
                        "short": a.get("shortName") or a.get("lastName") or a.get("displayName"),
                        "pos": (p.get("position") or {}).get("abbreviation"),
                        "place": int(p.get("formationPlace") or 0), "starter": bool(p.get("starter")),
                        "on": _flag(p.get("subbedIn")), "off": _flag(p.get("subbedOut"))})
    return {"team": r["team"]["id"], "formation": r.get("formation"), "players": players}


def compact_leaders(sm: dict) -> dict:
    """Each team's season leader for goals and assists, from the match summary."""
    out = {}
    for block in sm.get("leaders") or []:
        tid = block["team"]["id"]
        rows = []
        for cat in block.get("leaders") or []:
            if cat.get("name") not in ("goalsLeaders", "assistsLeaders"):
                continue
            for l in (cat.get("leaders") or [])[:1]:
                txt = l.get("shortDisplayValue") or l.get("displayValue") or ""
                nums = {k: int(v) for k, v in re.findall(r"\b([MGA]):\s*(\d+)", txt)}
                rows.append({"cat": cat.get("name"), "name": (l.get("athlete") or {}).get("displayName"),
                             "matches": nums.get("M"), "goals": nums.get("G"), "assists": nums.get("A")})
        out[tid] = rows
    return out


def compact_summary(sm: dict, final: bool) -> dict:
    lineups = {}
    for r in sm.get("rosters") or []:
        cr = compact_roster(r)
        if cr:
            lineups[r.get("homeAway")] = cr
    return {"lineups": lineups, "leaders": compact_leaders(sm), "final": final and bool(lineups)}


def update_matches(cache: dict, now: datetime | None = None) -> dict:
    """Lineups from each team's latest finished match, for teams playing soon,
    plus season leaders for the upcoming matches."""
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
            store[eid] = compact_summary(sm, ev["state"] == "post")
    store = {i: v for i, v in store.items() if i in wanted}
    save("espn_matches.json", store)
    return store


# --------------------------------------------------------------------- market

def market_exists(api: str, slug: str) -> bool | None:
    """True if Polymarket lists the event; None if the feed could not be reached."""
    data = get(api + "events", {"slug": slug})
    if data is None:
        return None
    return any(isinstance(e, dict) and e.get("slug") == slug for e in (data if isinstance(data, list) else []))


def market_tokens(cfg: dict, slug: str, info: dict) -> dict:
    """Price identifiers for one match: the three results, and who advances in a knockout game."""
    result = get(cfg["api"] + "markets", {"slug": [f"{slug}-{info['home']}", f"{slug}-draw", f"{slug}-{info['away']}"]})
    if not isinstance(result, list):
        return {}
    out = {}
    res = MK.tokens_from(result, slug, info["home"], info["away"])
    if res:
        out["result"] = res
    if info["knockout"]:
        names = {m.get("slug"): m.get("groupItemTitle") for m in result if isinstance(m, dict)}
        adv = get(cfg["api"] + "markets", {"slug": f"{slug}-{cfg.get('advance_suffix', 'team-to-advance')}"})
        adv = MK.advance_tokens(adv[0] if isinstance(adv, list) and adv else None,
                                names.get(f"{slug}-{info['home']}"), names.get(f"{slug}-{info['away']}"))
        if adv:
            out["advance"] = adv
    return out


def update_markets(cache: dict, now: datetime | None = None) -> dict:
    """Which Polymarket markets exist for matches around today and for the Cup winner.

    Kept: whether each market exists and, for a match, the identifiers its prices are
    published under (the site reads the prices themselves in the browser, during the
    match). A market that is found stays found; one that is not is looked for again
    every few hours, since markets open a few days before a match.
    """
    cfg = MK.config()
    if not cfg.get("api"):
        return {}
    now = now or datetime.now(timezone.utc)
    store = load("polymarket.json", {}) or {}
    seen = store.get("events", {})
    wanted, match_info = [], {}
    for ev in (cache.get("events") or {}).values():
        kick = datetime.fromisoformat(ev["date"].replace("Z", "+00:00"))
        if now - timedelta(days=1) <= kick <= now + timedelta(days=MARKET_DAYS):
            home, away = ev["home"].get("abbr"), ev["away"].get("abbr")
            slug = MK.match_slug(cfg, ev["date"], home, away)
            wanted.append(slug)
            if slug:
                codes = cfg.get("codes") or {}
                match_info[slug] = {"home": codes.get(home), "away": codes.get(away),
                                    "knockout": (ev.get("round") or "RS") != "RS"}
    wanted.append(MK.cup_slug(cfg, (cache.get("season") or {}).get("year")))
    for slug in filter(None, wanted):
        prev = seen.get(slug) or {}
        due = not prev.get("at") or now - datetime.fromisoformat(prev["at"]) >= timedelta(hours=MARKET_RECHECK_H)
        if not prev.get("ok"):
            if not due:
                continue
            ok = market_exists(cfg["api"], slug)
            if ok is None:
                continue
            prev = seen[slug] = {"ok": ok, "at": now.isoformat(timespec="seconds")}
            if not ok:
                continue
        info = match_info.get(slug)
        toks = prev.get("tokens") or {}
        missing = "result" not in toks or (info and info["knockout"] and "advance" not in toks)
        tried = prev.get("tried")
        if info and missing and (not tried or now - datetime.fromisoformat(tried) >= timedelta(hours=TOKENS_RECHECK_H)):
            fresh = market_tokens(cfg, slug, info)
            seen[slug] = {**prev, "tokens": {**toks, **fresh}, "tried": now.isoformat(timespec="seconds")}
            if not seen[slug]["tokens"]:
                del seen[slug]["tokens"]
    keep = {s for s in wanted if s} | {k for k, v in seen.items()
                                        if now - datetime.fromisoformat(v["at"]) < timedelta(days=45)}
    store = {"events": {k: v for k, v in sorted(seen.items()) if k in keep}}
    save("polymarket.json", store)
    stale = EXT_DIR / "market.json"
    if stale.exists():
        stale.unlink()
    return store


def watch_wait(cache: dict | None = None, now: datetime | None = None) -> int | None:
    """Minutes until the data should be refreshed again, or None when no match is on or near.

    Every WATCH_LIVE_MIN minutes from 90 minutes before a kickoff until the match is
    final (lineups, the locked forecast, the result); at most WATCH_MAX_MIN apart
    while a match is due within WATCH_AHEAD_H hours.
    """
    now = now or datetime.now(timezone.utc)
    if cache is None:
        cache = load("espn_events.json", {}) or {}
    nxt = None
    for ev in (cache.get("events") or {}).values():
        kick = datetime.fromisoformat(ev["date"].replace("Z", "+00:00"))
        if ev.get("state") == "in":
            return WATCH_LIVE_MIN
        if ev.get("state") == "pre":
            if now - timedelta(hours=4) <= kick <= now:      # due to have started: a late kickoff
                return WATCH_LIVE_MIN
            if kick > now and (nxt is None or kick < nxt):
                nxt = kick
    if nxt is None or nxt - now > timedelta(hours=WATCH_AHEAD_H):
        return None
    left = (nxt - now).total_seconds() / 60
    return int(max(WATCH_LIVE_MIN, min(WATCH_MAX_MIN, left - 90)))


def snapshot() -> None:
    teams = update_teams()
    CR.update([u for t in teams for u in (t.get("logo"), t.get("logo_dark"))], EXT_DIR / "crests.json")
    update_standings()
    cache = update_events()
    update_matches(cache)
    update_markets(cache)


if __name__ == "__main__":
    snapshot()
