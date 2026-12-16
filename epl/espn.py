"""Shot-by-shot match data from ESPN's public match feed.

ESPN's commentary for a Premier League match (from 2010-11 on) describes every
attempt in a fixed style, e.g.

  Attempt saved. Martin Paterson (Burnley) left footed shot from outside the box is
  saved in the bottom right corner. Assisted by Steven Fletcher.
  Goal! Arsenal 1, Bournemouth 0. Kai Havertz (Arsenal) converts the penalty with a
  left footed shot to the bottom left corner.

Each attempt is reduced to codes: result, body part, where it was taken from,
how it was set up, the minute, and the score just before it. Those feed our own
expected-goals model (epl/xg.py). The match's box score (shots, shots on target,
corners, red cards) is kept too, to fill in recent matches before the
football-data file has them.

Files, one pair per season:
  data/epl/raw/espn/<season>-matches.csv   one row per match
  data/epl/raw/espn/<season>-shots.csv     one row per attempt (and own goal)
"""
from __future__ import annotations

import csv
import io
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import requests

from . import fetch as F
from .paths import RAW

ESPN = "https://site.api.espn.com/apis/site/v2/sports/soccer/eng.1/"
HEADERS = {"User-Agent": "mls-forecast (+https://github.com/KA82205/mls-forecast)", "Accept": "application/json"}
DIR = RAW / "espn"
FIRST = "2010-11"          # the first season with full shot commentary
MATCH_COLS = ["id", "date", "home", "away", "home_id", "away_id", "hg", "ag",
              "hs", "as", "hst", "ast", "hc", "ac", "hr", "ar", "hpk", "apk", "comments", "attempts"]
SHOT_COLS = ["id", "side", "period", "minute", "result", "body", "zone", "assist", "score_h", "score_a"]

GOAL_SCORE = re.compile(r"^(?:Goal!|Own Goal by [^.]*\.)\s*(.+?)\s(\d+),\s(.+?)\s(\d+)\.")
TEAM_IN = re.compile(r"\(([^()]+)\)")
MINUTE = re.compile(r"(\d+)'(?:\s*\+\s*(\d+)')?")


def get(url, params=None):
    for attempt in range(4):
        try:
            r = requests.get(url, params=params, headers=HEADERS, timeout=40)
            if r.status_code == 200:
                return r.json()
            if r.status_code in (400, 404):
                return None
        except (requests.RequestException, ValueError):
            pass
        time.sleep(2 * (attempt + 1))
    return None


# ------------------------------------------------------------------ parsing

def result_of(text: str) -> str | None:
    t = text.strip()
    if t.startswith("Own Goal"):
        return "own_goal"
    if t.startswith("Goal!"):
        return "pen_goal" if "penalty" in t.lower() else "goal"
    if t.startswith("Penalty saved"):
        return "pen_saved"
    if t.startswith("Penalty missed"):
        return "pen_missed"
    if t.startswith("Attempt saved"):
        return "saved"
    if t.startswith("Attempt missed"):
        return "missed"
    if t.startswith("Attempt blocked"):
        return "blocked"
    if re.search(r"\bhits the (?:bar|left post|right post|top of the bar|crossbar|post)\b", t):
        return "woodwork"
    return None


def body_of(t: str) -> str:
    t = t.lower()
    if "right footed" in t:
        return "right"
    if "left footed" in t:
        return "left"
    if "header" in t or "headed" in t:
        return "head"
    return "other"


def zone_of(t: str, result: str) -> str:
    t = t.lower()
    if result.startswith("pen"):
        return "pen"
    if "very close range" in t:
        return "vcr"
    if "six yard box" in t:
        return "six"
    if "centre of the box" in t:
        return "cb"
    if re.search(r"(left|right) side of the box", t):
        return "side"
    if "long range" in t or "more than 35 yards" in t or "more than 40 yards" in t:
        return "long"
    if "difficult angle" in t:
        return "angle"
    if "outside the box" in t:
        return "out"
    return "unk"


def assist_of(t: str) -> str:
    t = t.lower()
    if "direct free kick" in t:
        return "dfk"
    if "following a corner" in t:
        return "corner"
    if "set piece situation" in t:
        return "setpiece"
    if "fast break" in t:
        return "fastbreak"
    if "through ball" in t:
        return "through"
    if "with a cross" in t:
        return "cross"
    if "headed pass" in t:
        return "headpass"
    if "assisted by" in t:
        return "pass"
    return "none"


def minute_of(item: dict) -> tuple[int, float]:
    """(period, minute as a number: 45+2 -> 45.02, so stoppage time sorts after 45)."""
    disp = ((item.get("time") or {}).get("displayValue") or "")
    m = MINUTE.search(disp)
    if not m:
        return 0, -1.0
    base, extra = int(m.group(1)), int(m.group(2) or 0)
    play = item.get("play") if isinstance(item.get("play"), dict) else {}
    period = (play.get("period") or {}).get("number") if isinstance(play.get("period"), dict) else None
    if not period:
        period = 1 if base <= 45 else 2 if base <= 90 else 3
    return int(period), base + extra / 100.0


def side_of(text: str, home_names: list[str], away_names: list[str]) -> str | None:
    from .teams import same
    m = TEAM_IN.search(text)
    if not m:
        return None
    team = m.group(1)
    h = any(same(team, n) for n in home_names if n)
    a = any(same(team, n) for n in away_names if n)
    return "H" if h and not a else "A" if a and not h else None


def parse_summary(sm: dict) -> tuple[dict, list[dict]]:
    """Match row and attempts from one ESPN summary."""
    comp = ((sm.get("header") or {}).get("competitions") or [{}])[0]
    sides = {c.get("homeAway"): c for c in comp.get("competitors") or []}
    h, a = sides.get("home") or {}, sides.get("away") or {}

    def names(c):
        t = c.get("team") or {}
        return [t.get("displayName"), t.get("shortDisplayName"), t.get("name"), t.get("location")]

    hn, an = names(h), names(a)
    box = {}
    for t in (sm.get("boxscore") or {}).get("teams") or []:
        s = {x.get("name"): x.get("displayValue") for x in t.get("statistics") or []}
        box[t.get("homeAway") or ("home" if (t.get("team") or {}).get("id") == (h.get("team") or {}).get("id") else "away")] = s

    def stat(side, name):
        v = (box.get(side) or {}).get(name)
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return ""

    com = sm.get("commentary") or []
    order = sorted(range(len(com)), key=lambda i: (minute_of(com[i])[0], minute_of(com[i])[1], i))
    shots, sh, sa = [], 0, 0
    for i in order:
        item = com[i]
        text = (item.get("text") or "").strip()
        res = result_of(text)
        if not res:
            continue
        period, minute = minute_of(item)
        g = GOAL_SCORE.match(text)
        if res == "own_goal":
            if g:
                nh, na = int(g.group(2)), int(g.group(4))
                side = "H" if nh > sh else "A" if na > sa else None
                shots.append({"side": side or "", "period": period, "minute": minute, "result": res, "body": "",
                              "zone": "", "assist": "", "score_h": sh, "score_a": sa})
                sh, sa = nh, na
            continue
        side = side_of(text, hn, an)
        if res in ("goal", "pen_goal") and g:
            nh, na = int(g.group(2)), int(g.group(4))
            side = side or ("H" if nh > sh else "A" if na > sa else None)
        shots.append({"side": side or "", "period": period, "minute": minute, "result": res, "body": body_of(text),
                      "zone": zone_of(text, res), "assist": assist_of(text), "score_h": sh, "score_a": sa})
        if res in ("goal", "pen_goal"):
            if g:
                sh, sa = int(g.group(2)), int(g.group(4))
            elif side == "H":
                sh += 1
            elif side == "A":
                sa += 1

    def score(c):
        try:
            return int(c.get("score"))
        except (TypeError, ValueError):
            return ""

    row = {"date": comp.get("date") or "", "home": (h.get("team") or {}).get("displayName", ""),
           "away": (a.get("team") or {}).get("displayName", ""), "home_id": (h.get("team") or {}).get("id", ""),
           "away_id": (a.get("team") or {}).get("id", ""), "hg": score(h), "ag": score(a),
           "hs": stat("home", "totalShots"), "as": stat("away", "totalShots"),
           "hst": stat("home", "shotsOnTarget"), "ast": stat("away", "shotsOnTarget"),
           "hc": stat("home", "wonCorners"), "ac": stat("away", "wonCorners"),
           "hr": stat("home", "redCards"), "ar": stat("away", "redCards"),
           "hpk": stat("home", "penaltyKickShots"), "apk": stat("away", "penaltyKickShots"),
           "comments": len(com), "attempts": sum(1 for s in shots if s["result"] != "own_goal")}
    return row, shots


# ------------------------------------------------------------- the schedule

def season_events(lbl: str) -> list[dict]:
    """Every finished league match of a season: [{"id", "date"}]."""
    y = F.start_year(lbl)
    found: dict[str, dict] = {}
    d = get(ESPN + "scoreboard", {"dates": f"{y}0701-{y + 1}0630", "limit": 1000})
    for e in (d or {}).get("events") or []:
        found[e["id"]] = e
    if len(found) < 300:                     # no range support: walk the season's match days
        cal = get(ESPN + "scoreboard", {"dates": f"{y}0901"})
        days = []
        for c in (((cal or {}).get("leagues") or [{}])[0].get("calendar") or []):
            v = c if isinstance(c, str) else (c.get("startDate") or c.get("value") or "")
            if v:
                days.append(v[:10].replace("-", ""))
        for day in sorted(set(days)):
            dd = get(ESPN + "scoreboard", {"dates": day})
            for e in (dd or {}).get("events") or []:
                found[e["id"]] = e
    out = []
    for e in found.values():
        if ((e.get("status") or {}).get("type") or {}).get("state") == "post":
            out.append({"id": e["id"], "date": e.get("date")})
    return sorted(out, key=lambda e: (e["date"], e["id"]))


# -------------------------------------------------------------------- files

def paths(lbl: str):
    return DIR / f"{lbl}-matches.csv", DIR / f"{lbl}-shots.csv"


def read_csv(p) -> list[dict]:
    if not p.exists():
        return []
    with p.open(newline="") as f:
        return list(csv.DictReader(f))


def write_csv(p, cols, rows) -> None:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n", extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists() or p.read_text() != buf.getvalue():
        p.write_text(buf.getvalue())


def one(eid: str):
    sm = get(ESPN + "summary", {"event": eid})
    if not sm:
        return eid, None, None
    row, shots = parse_summary(sm)
    return eid, row, shots


def update_season(lbl: str, deadline: float | None = None, workers: int = 4) -> int:
    """Fetch the finished matches of a season not saved yet. Returns how many were added."""
    pm, ps = paths(lbl)
    matches = {r["id"]: r for r in read_csv(pm)}
    shots = read_csv(ps)
    todo = [e["id"] for e in season_events(lbl) if e["id"] not in matches]
    added = 0
    with ThreadPoolExecutor(workers) as pool:
        for k in range(0, len(todo), 40):
            if deadline and time.time() > deadline:
                break
            for eid, row, sh in pool.map(one, todo[k:k + 40]):
                if row is None or row["hg"] == "":
                    continue
                matches[eid] = {"id": eid, **row}
                shots += [{"id": eid, **s} for s in sh]
                added += 1
    rows = sorted(matches.values(), key=lambda r: (r["date"], r["id"]))
    keep = set(matches)
    shots = [s for s in shots if s["id"] in keep]
    order = {r["id"]: i for i, r in enumerate(rows)}
    shots.sort(key=lambda s: (order[s["id"]], int(s["period"] or 0), float(s["minute"] or 0)))
    write_csv(pm, MATCH_COLS, rows)
    write_csv(ps, SHOT_COLS, shots)
    return added


def update(tokens: list[str], minutes: float = 95.0, today: date | None = None) -> None:
    """'all' = every season from 2010-11; 'current' = the season in progress, plus any
    earlier season not finished downloading. Stops starting new work after `minutes`."""
    today = today or date.today()
    now = F.season_of(today)
    deadline = time.time() + minutes * 60
    labels = []
    for tok in tokens:
        if tok in ("all", "current"):
            for s in F.seasons_between(FIRST, now):
                done = len(read_csv(paths(s)[0])) >= 375      # a full season is 380 matches
                if tok == "all" or not done or s == now:
                    labels.append(s)
        else:
            labels.append(tok)
    for s in dict.fromkeys(labels):
        if time.time() > deadline:
            print("  time is up; the rest next run")
            break
        n = update_season(s, deadline)
        total = len(read_csv(paths(s)[0]))
        print(f"  {s}: +{n} matches ({total} saved)", flush=True)
