"""Build the site's data file from the model, the match history and the ESPN snapshots.

Reads   data/raw (match history), data/ext (schedule, standings, lineups), config/
Writes  docs/data/forecast.json and data/locked.json (pre-match forecasts, frozen at kickoff)

Works for any point of any season. The phase is read from the schedule:
  preseason / regular   league matches still to play: the rest of the season is
                        simulated, then the playoffs, from each simulated table
  playoffs              the bracket is filled from the final table and results so far
  complete              the final has been played
  offseason             ESPN lists no matches for the season
"""
from __future__ import annotations

import copy
import json
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from . import explain as EXPLAIN
from . import history as HIST
from . import league as L
from .data import load_all
from .dixon_coles import score_matrix, wdl
from .fetch import DATA_DIR
from .insights import form, match_insights, record, team_log
from .playoffs import ET_FATIGUE, ET_SHARE, SHOOTOUT_HOME, match_advance
from .ratings import Params, walk
from .seasons import saved

ROOT = Path(__file__).resolve().parent.parent
EXT = ROOT / "data" / "ext"
CONFIG = ROOT / "config"
OUT = ROOT / "output"
SITE = ROOT / "docs" / "data"
LOCKED = ROOT / "data" / "locked.json"
HISTORY_ARCHIVE = ROOT / "data" / "history.json"
EASTERN = ZoneInfo("America/New_York")
RECENT_DAYS = 4        # finished matches stay on the site this long
AHEAD_DAYS = 8         # upcoming matches listed this far ahead (at least one match day)


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text()) if path.exists() else default
    except json.JSONDecodeError:
        return default


def rnd(x, n=4):
    return None if x is None else round(float(x), n)


def norm(name: str, aliases: dict) -> str:
    s = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode().lower()
    s = " ".join(re.sub(r"[^a-z0-9 ]", " ", s).split())
    s = aliases.get(s, s)
    return " ".join(t for t in s.split() if t not in {"fc", "sc", "cf"})


def link_teams(asa: pd.DataFrame, espn: list[dict], aliases: dict) -> dict[str, str]:
    """ESPN team id -> model team id. Clubs are matched on normalised names; a club
    the match history does not know yet (an expansion side) gets its own id."""
    by_name = {norm(r.team_name, aliases): r.team_id for r in asa.itertuples(index=False)}
    out = {}
    for t in espn:
        out[t["id"]] = by_name.get(norm(t["name"], aliases)) or f"espn-{t['id']}"
    return out


def top_scores(lh: float, la: float, rho: float, k: int = 5) -> list[dict]:
    P = score_matrix(lh, la, rho)
    idx = np.argsort(P.ravel())[::-1][:k]
    return [{"h": int(i // P.shape[1]), "a": int(i % P.shape[1]), "p": rnd(P.ravel()[i])} for i in idx]


def played(e: dict) -> bool:
    return e["state"] == "post" and e["home"]["score"] is not None and e["away"]["score"] is not None


def still_to_play(e: dict) -> bool:
    if played(e):
        return False
    return not re.search(r"CANCEL|ABANDON", e.get("status") or "")


def market_code(dt_local: datetime, home: str, away: str, codes: dict) -> str:
    return f"{dt_local:%y}{dt_local:%b}{dt_local:%d}".upper() + codes.get(home, home) + codes.get(away, away)


# -------------------------------------------------------------------- history

def build_history(m: pd.DataFrame, archive: dict, mid_of: dict, known: dict, asa_teams: pd.DataFrame) -> None:
    """docs/data/history.json: the published record and the held-out replay."""
    meta = read_json(OUT / "backtest_validation.json") or {}
    pv = read_json(CONFIG / "params_validation.json")
    labels = sorted(m["season"].unique())
    test = [s for s in labels if meta and meta["test"][0] <= s <= meta["test"][1]]
    train = [s for s in labels if meta and meta["train"][0] <= s <= meta["train"][1]]
    abbr = dict(zip(asa_teams.team_id, asa_teams.team_abbreviation))
    abbr.update({mid_of[k]: t["abbr"] for k, t in known.items() if k in mid_of})
    out = {"published": sorted(archive.values(), key=lambda r: (r["date"], r["id"]))}
    if pv and test:
        out["replay"] = {"seasons": test, "train": [train[0], train[-1]] if train else None,
                         "rows": HIST.replay(m, Params(**pv), test, abbr)}
        out["base"] = HIST.base_rates(m, train)
    path = SITE / "history.json"
    text = json.dumps(out, ensure_ascii=False, separators=(",", ":")) + "\n"
    if not path.exists() or path.read_text() != text:
        SITE.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


# ---------------------------------------------------------------------- build

def build(now: datetime | None = None, sims: int = 20000, write: bool = True) -> dict:
    now = now or datetime.now(timezone.utc)
    cfg = L.load_config(CONFIG / "league.json")
    p = Params(**read_json(CONFIG / "params.json", {}))
    labels = saved(DATA_DIR)
    m = load_all(labels, DATA_DIR)
    st, _, _ = walk(m, p)
    asa_teams = pd.read_csv(DATA_DIR / "teams.csv")

    espn_teams = read_json(EXT / "espn_teams.json", []) or []
    standings = read_json(EXT / "espn_standings.json", []) or []
    cache = read_json(EXT / "espn_events.json", {}) or {}
    store = read_json(EXT / "espn_matches.json", {}) or {}
    info = cache.get("season") or {}
    events = sorted((cache.get("events") or {}).values(), key=lambda e: e["date"])
    # league clubs: the standings, plus any club with a real schedule (an expansion side
    # before the standings list it). One-off exhibitions such as the All-Star Game drop out.
    games_of = {}
    for e in events:
        for side in ("home", "away"):
            games_of[e[side]["id"]] = games_of.get(e[side]["id"], 0) + 1
    clubs = {s["id"] for s in standings} | {t for t, n in games_of.items() if n >= 5}
    if clubs:
        events = [e for e in events if e["home"]["id"] in clubs and e["away"]["id"] in clubs]

    # ---- teams in play this season (ESPN ids), linked to the match history
    known = {t["id"]: t for t in espn_teams}
    for e in events:                      # a club missing from the team list
        for side in ("home", "away"):
            known.setdefault(e[side]["id"], {"id": e[side]["id"], "abbr": e[side]["abbr"],
                                             "name": e[side]["abbr"], "short": e[side]["abbr"]})
    mid_of = link_teams(asa_teams, list(known.values()), cfg.get("name_aliases", {}))
    in_season = {e[s]["id"] for e in events for s in ("home", "away")} | {s["id"] for s in standings}
    if not in_season:                     # nothing from ESPN: fall back to the newest season of history
        last = m[m["season"] == labels[-1]]
        back = {v: k for k, v in mid_of.items()}
        in_season = {back[t] for t in set(last.home_id) | set(last.away_id) if t in back}
    ids = sorted(mid_of[e] for e in in_season)                   # model ids
    espn_of = {mid_of[e]: known[e] for e in in_season}
    abbr = {t: espn_of[t]["abbr"] for t in ids}
    by_abbr = {v: k for k, v in abbr.items()}
    short = {mid_of[k]: (t.get("short") or t["name"]) for k, t in known.items()}

    # ---- a season ESPN has started but the match history has not reached yet:
    # apply the between-seasons carryover now, so opening-day forecasts use it
    first_day = pd.Timestamp(events[0]["date"]) if events else None
    asa_played = m.loc[m["played"], "date"]
    if first_day is not None and not (asa_played >= first_day - pd.Timedelta(days=1)).any():
        st = copy.deepcopy(st)
        st.new_season(f"upcoming-{info.get('name') or first_day.year}", ids, p)
    lam = lambda h, a: st.lambdas(h, a, p)

    # ---- phase, format, table
    conf_names = list(cfg.get("conferences", {}).keys())
    conf_of = {mid_of[s["id"]]: s["conference"] for s in standings if s["id"] in mid_of}
    conferences = [c for c in conf_names if c in conf_of.values()] or sorted(set(conf_of.values()))
    league_ev = [e for e in events if e["round"] == "RS"]
    playoff_ev = [e for e in events if e["round"] != "RS"]
    remaining = [e for e in league_ev if still_to_play(e)]
    fmt = L.format_for(info.get("start") or (events[0]["date"] if events else None), cfg)

    results = [(mid_of[e["home"]["id"]], mid_of[e["away"]["id"]], e["home"]["score"], e["away"]["score"])
               for e in league_ev if played(e)]
    computed = L.table_from_results(results, ids, cfg)
    official = {}
    for s in standings:
        if s["id"] in mid_of:
            official[mid_of[s["id"]]] = {"played": s["played"], "w": s["wins"], "d": s["draws"], "l": s["losses"],
                                         "gf": s["gf"], "ga": s["ga"], "gd": s["gf"] - s["ga"], "pts": s["points"],
                                         "rank": s["rank"]}
    # the league's own table (official tiebreakers, any deductions) unless it lags the results
    use_official = bool(official) and all(t in official and official[t]["played"] >= computed[t]["played"]
                                          for t in ids)
    table = {t: (official.get(t) if use_official and t in official else computed[t]) for t in ids}
    tb = cfg["tiebreakers"]
    order = {}
    for c in conferences:
        members = [t for t in ids if conf_of.get(t) == c]
        if use_official:
            order[c] = sorted(members, key=lambda t: (official.get(t, {}).get("rank") or 99, t))
        else:
            order[c] = L.rank(table, members, tb)
    better = {t: float(L.rank_key(table[t]["pts"], table[t]["w"], table[t]["gd"], table[t]["gf"], tb)) for t in ids}

    if not events:
        phase = "offseason"
    elif remaining:
        phase = "preseason" if not results else "regular"
    else:
        phase = "playoffs"

    # ---- bracket from the final table and the playoff results so far
    bracket = None
    if phase == "playoffs":
        seeds = {c: order[c][:fmt.per_conference] for c in conferences}
        games = [{"id": e["id"], "date": e["date"], "state": e["state"],
                  "home": mid_of[e["home"]["id"]], "away": mid_of[e["away"]["id"]],
                  "score": [e["home"]["score"], e["away"]["score"]], "pens": [e["home"]["pens"], e["away"]["pens"]],
                  "winner": mid_of[e["home"]["id"]] if e["home"]["winner"] else
                            mid_of[e["away"]["id"]] if e["away"]["winner"] else None} for e in playoff_ev]
        bracket = L.resolve_bracket(fmt, conferences, seeds, better, games)
        if bracket.get("Final", {}).get("winner"):
            phase = "complete"

    # ---- the simulation
    M = L.Matchups(ids, lam, p.rho)
    ix = M.idx
    proj: dict[str, dict] = {}
    if phase in ("preseason", "regular"):
        fixtures = [(mid_of[e["home"]["id"]], mid_of[e["away"]["id"]]) for e in remaining]
        proj = L.simulate_season(ids, conf_of, conferences, table, fixtures, lam, p.rho, fmt, cfg, n=sims)
    elif bracket is not None:
        rng = np.random.default_rng(7)
        seed_arr = {c: np.tile(np.array([ix[t] for t in order[c][:fmt.per_conference]]), (sims, 1))
                    for c in conferences}
        strength = np.tile(np.array([better[t] for t in ids]), (sims, 1))
        decided, series = {}, {}
        for s in L.slots(bracket, conferences):
            if s["winner"]:
                decided[s["key"]] = ix[s["winner"]]
            elif s["best_of"] > 1 and sum(s["wins"]) and all(s["teams"]):
                series[s["key"]] = (ix[s["teams"][0]], ix[s["teams"][1]], tuple(s["wins"]))
        counts = L.simulate_playoffs(fmt, conferences, seed_arr, strength, M, rng, decided, series)
        proj = {t: {k: v[ix[t]] / sims for k, v in counts.items()} for t in ids}

    # ---- teams
    order_power = sorted(ids, key=lambda t: -(np.exp(st.mu + st.a.get(t, 0)) - np.exp(st.mu - st.d.get(t, 0))))
    power = {t: i + 1 for i, t in enumerate(order_power)}
    coach = {}
    mfile = DATA_DIR / "managers.csv"
    if mfile.exists() and labels:
        managers = pd.read_csv(mfile)
        raw = pd.read_csv(DATA_DIR / labels[-1] / "games.csv").sort_values("date_time_utc")
        if {"manager_id", "manager_name"} <= set(managers.columns) and \
                {"home_manager_id", "away_manager_id"} <= set(raw.columns):
            mname = dict(zip(managers["manager_id"], managers["manager_name"]))
            for r in raw[raw["status"] == "FullTime"].itertuples(index=False):
                for tid, mid in ((r.home_team_id, r.home_manager_id), (r.away_team_id, r.away_manager_id)):
                    if isinstance(mname.get(mid), str):
                        coach[tid] = mname[mid]

    season_start = pd.Timestamp(info.get("start") or events[0]["date"]).tz_localize(None).tz_localize("UTC") \
        if (info.get("start") or events) else None
    this_season = m if season_start is None else m[m["date"] >= season_start - pd.Timedelta(days=1)]
    seeds_now = {t: i + 1 for c in conferences for i, t in enumerate(order[c][:fmt.per_conference])} \
        if phase in ("playoffs", "complete") else {}
    eliminated = set()
    if bracket:
        for s in L.slots(bracket, conferences):
            if s["winner"]:
                eliminated |= {t for t in s["teams"] if t and t != s["winner"]}
        eliminated |= {t for t in ids if t not in seeds_now}

    teams = {}
    for t in ids:
        e = espn_of[t]
        gf, ga = float(np.exp(st.mu + st.a.get(t, 0))), float(np.exp(st.mu - st.d.get(t, 0)))
        log_all = team_log(m, t)
        log_now = team_log(this_season, t)
        row = table.get(t, {})
        c = conf_of.get(t)
        teams[abbr[t]] = {
            "abbr": abbr[t], "name": e["name"], "short": e.get("short") or e["name"],
            "color": e.get("color"), "alt": e.get("alt"), "logo": e.get("logo"), "logo_dark": e.get("logo_dark"),
            "conference": c, "rank": (order.get(c, []).index(t) + 1) if c in order and t in order[c] else None,
            "seed": seeds_now.get(t), "played": row.get("played", 0), "points": row.get("pts", 0),
            "w": row.get("w", 0), "d": row.get("d", 0), "l": row.get("l", 0),
            "gf": row.get("gf", 0), "ga": row.get("ga", 0), "gd": row.get("gd", 0),
            "xgf": rnd(gf, 3), "xga": rnd(ga, 3), "net": rnd(gf - ga, 3), "power": power[t],
            "form": form(log_all, short), "home": record(log_now[log_now.ha == "H"]),
            "away": record(log_now[log_now.ha == "A"]), "coach": coach.get(t),
            "alive": (t not in eliminated) if bracket else bool(proj.get(t, {}).get("Playoffs", 1) > 0),
        }

    data_through = asa_played.max().tz_convert(EASTERN).strftime("%Y-%m-%d") if len(asa_played) else None
    out = {
        "season": {"label": info.get("name") or (labels[-1] if labels else ""), "phase": phase,
                   "start": info.get("start"), "end": info.get("end"),
                   "league_left": len(remaining), "league_played": len(results)},
        "data_through": data_through,
        "model": {"mu": rnd(st.mu), "home": rnd(st.home), "rho": rnd(p.rho), "et_share": rnd(ET_SHARE),
                  "et_fatigue": ET_FATIGUE, "shootout_home": SHOOTOUT_HOME, "sims": sims,
                  "first_season": labels[0] if labels else None, "seasons": len(labels), "matches": int(m["played"].sum()),
                  "params": {k: rnd(v, 4) for k, v in p.to_dict().items()},
                  "fit": read_json(CONFIG / "fit.json"),
                  "red_card": {"own": 0.67, "opponent": 1.25}},
        "format": fmt.to_json(),
        "rules": {"tiebreakers": cfg["tiebreakers"], "points": cfg["points"]},
        "teams": teams,
        "standings": {c: [abbr[t] for t in order[c]] for c in conferences},
    }

    # ---- projections and title race
    rounds_all = [*fmt.rounds, fmt.final]
    odds = []
    for t in ids:
        pr = proj.get(t)
        if not pr:
            continue
        row = {"team": abbr[t], "conference": conf_of.get(t), "seed": seeds_now.get(t),
               "alive": teams[abbr[t]]["alive"], "playoffs": rnd(pr.get("Playoffs", 0)),
               "reach": {r.key: rnd(pr.get(r.key, 0)) for r in rounds_all}, "champion": rnd(pr.get("Champion", 0))}
        if "proj_pts" in pr:
            row.update({"proj_pts": rnd(pr["proj_pts"], 1), "shield": rnd(pr["shield"]), "first": rnd(pr["first"])})
        if bracket is not None and t not in seeds_now:
            continue
        odds.append(row)
    out["odds"] = sorted(odds, key=lambda r: (-r["champion"], -r["reach"].get(fmt.final.key, 0),
                                              -(r.get("proj_pts") or 0), r["seed"] or 99, r["team"]))

    if bracket is not None:
        def pack(s):
            a, b = s["teams"]
            prob = None
            rd = fmt.round(s["round"])
            if a and b and not s["winner"]:
                pa = float(M.advance(np.array([ix[a]]), np.array([ix[b]]), rd, tuple(s["wins"]))[0])
                prob = [rnd(pa), rnd(1 - pa)]
            return {"key": s["key"], "round": s["round"], "best_of": s["best_of"], "from": s.get("from"),
                    "teams": [abbr.get(a), abbr.get(b)], "seeds": [seeds_now.get(a), seeds_now.get(b)],
                    "wins": s["wins"], "agg": s["agg"], "winner": abbr.get(s["winner"]),
                    "host": abbr.get(s["host"]), "prob": prob,
                    "games": [{**g, "home": abbr.get(g["home"])} for g in s["games"]]}
        out["bracket"] = {c: {k: [pack(s) for s in lst] for k, lst in bracket[c].items()} for c in conferences}
        if "Final" in bracket:
            out["bracket"]["Final"] = pack(bracket["Final"])

    # ---- matches: recent results and what is coming up
    avail = read_json(CONFIG / "availability.json", {}) or {}
    market = read_json(CONFIG / "market.json", {}) or {}
    prices = (read_json(EXT / "market.json", {}) or {}) if market.get("enabled") else {}
    locked = read_json(LOCKED, {}) or {}
    slot_of = {}
    if bracket is not None:
        for s in L.slots(bracket, conferences):
            for g in s["games"]:
                slot_of[g["id"]] = s
    nowts = pd.Timestamp(now)
    upcoming = [e for e in events if still_to_play(e) and pd.Timestamp(e["date"]) > nowts - pd.Timedelta(hours=4)]
    horizon = nowts + pd.Timedelta(days=AHEAD_DAYS)
    if upcoming:                                   # after a break, still show the next round in full
        first_local = pd.Timestamp(upcoming[0]["date"]).tz_convert(EASTERN).normalize()
        horizon = max(horizon, (first_local + pd.Timedelta(days=4)).tz_convert("UTC"))
    window = [e for e in events
              if (pd.Timestamp(e["date"]) >= nowts - pd.Timedelta(days=RECENT_DAYS) or e["state"] == "in")
              and pd.Timestamp(e["date"]) <= horizon]
    ranks = {t: {"net": power[t], "of": len(ids)} for t in ids}
    matches = []
    for e in window:
        H, A = mid_of[e["home"]["id"]], mid_of[e["away"]["id"]]
        if H not in abbr or A not in abbr:
            continue
        hab, aab = abbr[H], abbr[A]
        kickoff = pd.Timestamp(e["date"])
        s = slot_of.get(e["id"])
        knockout = e["round"] != "RS"
        rd = fmt.round(s["round"]) if s else None
        fc = locked.get(e["id"])
        if e["state"] == "pre" and kickoff > nowts:
            lh, la = lam(H, A)
            hw, dr, aw = wdl(lh, la, p.rho)
            fc = {"home_win": rnd(hw), "draw": rnd(dr), "away_win": rnd(aw),
                  "home_xg": rnd(lh, 2), "away_xg": rnd(la, 2), "scores": top_scores(lh, la, p.rho),
                  "knockout": knockout, "data_through": data_through}
            extra, ser = True, None
            if knockout:
                extra = rd.extra_time if rd else True
                win = match_advance(lh, la, p.rho, extra_time=extra)
                adv = win
                if s and rd and rd.best_of > 1 and all(s["teams"]):
                    f0, s0 = s["teams"]
                    pf = float(M.advance(np.array([ix[f0]]), np.array([ix[s0]]), rd, tuple(s["wins"]))[0])
                    adv = pf if H == f0 else 1 - pf
                    ser = {"first": f0, "wins": s["wins"]}
                fc.update({"home_match": rnd(win), "away_match": rnd(1 - win), "home_advance": rnd(adv),
                           "away_advance": rnd(1 - adv), "extra_time": extra, "best_of": rd.best_of if rd else 1})
            prev = locked.get(e["id"]) or {}
            same = {k: v for k, v in prev.items() if k not in ("made", "why")} == fc
            fc["made"] = prev.get("made") if same and prev.get("made") else now.isoformat(timespec="minutes")
            # how the forecast was reached, locked with it at kickoff
            fc["why"] = EXPLAIN.breakdown(st, p, H, A, knockout, extra, ser)
            locked[e["id"]] = fc
        local = kickoff.tz_convert(EASTERN)
        sinfo = store.get(e["id"], {})
        lineups = {}
        for side, tid in (("home", e["home"]["id"]), ("away", e["away"]["id"])):
            lu = (sinfo.get("lineups") or {}).get(side)
            if lu:
                lineups[side] = {**lu, "source": "confirmed"}
                continue
            for prev in reversed(events):
                if prev["state"] != "post" or prev["date"] >= e["date"]:
                    continue
                ps = "home" if prev["home"]["id"] == tid else "away" if prev["away"]["id"] == tid else None
                plu = (store.get(prev["id"], {}).get("lineups") or {}).get(ps) if ps else None
                if plu:
                    opp = prev["away"]["id"] if ps == "home" else prev["home"]["id"]
                    lineups[side] = {**plu, "source": "last",
                                     "from": {"opp": abbr.get(mid_of.get(opp)), "ha": "H" if ps == "home" else "A",
                                              "date": pd.Timestamp(prev["date"]).tz_convert(EASTERN).strftime("%Y-%m-%d")}}
                    break
        leaders = {"home": (sinfo.get("leaders") or {}).get(e["home"]["id"], []),
                   "away": (sinfo.get("leaders") or {}).get(e["away"]["id"], [])}
        day = local.strftime("%Y-%m-%d")
        covered = day in (avail.get("covers") or [])
        series = (market.get("series") or {}).get("advance" if knockout else "game", "")
        code = market_code(local, hab, aab, market.get("codes") or {})
        links = market.get("links") or {}
        mk = {"provider": market.get("provider"), "note": market.get("display_note")}
        if links.get("event") and series:
            mk["url"] = links["event"].format(series=series, suffix=code)
        if prices:
            quote = (prices.get("series", {}).get("advance" if knockout else "game") or {}).get(f"{series}-{code}")
            if quote:
                mk["advance" if knockout else "game"] = quote
                mk["fetched"] = prices.get("fetched")
        conf = s["conference"] if s else (conf_of.get(H) if knockout else "")
        matches.append({
            "id": e["id"], "date": e["date"], "day": day, "round": s["round"] if s else e["round"],
            "round_name": rd.name if rd else ("Regular season" if not knockout else "Playoffs"),
            "knockout": knockout, "conference": conf or "",
            "venue": e["venue"], "city": e["city"], "home": hab, "away": aab,
            "state": e["state"], "status": e["status"],
            "score": [e["home"]["score"], e["away"]["score"]], "pens": [e["home"]["pens"], e["away"]["pens"]],
            "winner": hab if e["home"]["winner"] else aab if e["away"]["winner"] else None,
            "details": [{**d, "team": abbr.get(mid_of.get(d["team"]))} for d in e["details"]],
            "forecast": fc, "lineups": lineups, "leaders": leaders,
            "insights": match_insights(m, H, A, short, kickoff, leaders, {"home": ranks[H], "away": ranks[A]})
            if e["state"] != "post" else [],
            "availability": {"published": covered, "source": avail.get("source"), "url": avail.get("url"),
                             "updated": avail.get("updated"),
                             "home": (avail.get("teams") or {}).get(hab, []) if covered else [],
                             "away": (avail.get("teams") or {}).get(aab, []) if covered else []},
            "market": mk,
        })
    if write:
        LOCKED.write_text(json.dumps(locked, indent=1, sort_keys=True) + "\n")
    out["matches"] = matches

    # ---- forecast history: published (graded once final) and the held-out replay
    round_of = {}
    for e in events:
        s = slot_of.get(e["id"])
        if s:
            r = fmt.round(s["round"])
            round_of[e["id"]] = f"{(s['conference'] + ' ') if s['conference'] else ''}{r.name if r else ''}".strip()
        elif e["round"] != "RS":
            round_of[e["id"]] = "Playoffs"
    espn_abbr = {k: v["abbr"] for k, v in known.items()}
    archive = HIST.update_archive(events, locked, espn_abbr, out["season"]["label"], round_of,
                                  HISTORY_ARCHIVE) if write else read_json(HISTORY_ARCHIVE, {}) or {}
    if write:
        build_history(m, archive, mid_of, known, asa_teams)
    if market.get("provider"):
        cup = (market.get("series") or {}).get("cup")
        out["market"] = {"provider": market["provider"], "note": market.get("display_note"),
                         "cup_url": (market.get("links") or {}).get("series", "").format(series=cup.lower()) if cup else None}

    for name, key in (("calibration_validation", "calibration"), ("ablation_validation", "ablation")):
        f = OUT / f"{name}.csv"
        if f.exists():
            out[key] = json.loads(pd.read_csv(f).round(4).to_json(orient="records"))
    meta = read_json(OUT / "backtest_validation.json")
    if meta:
        out["validation"] = meta

    old = read_json(SITE / "forecast.json", {}) or {}
    stamp = now.isoformat(timespec="minutes")
    if {k: v for k, v in old.items() if k != "updated"} == json.loads(json.dumps(out)):
        out = {"updated": old.get("updated", stamp), **out}   # nothing changed: keep the old stamp
    else:
        out = {"updated": stamp, **out}
        if write:
            SITE.mkdir(parents=True, exist_ok=True)
            (SITE / "forecast.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")) + "\n")
    return out
