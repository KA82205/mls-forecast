"""Build the Premier League page's data from the model, the match history and ESPN.

Reads   data/epl/raw (history), data/epl/ext (schedule, table, lineups), config/epl/
Writes  docs/premier-league/data/forecast.json, docs/premier-league/data/history.json,
        data/epl/locked.json (pre-match forecasts, frozen at kickoff) and
        data/epl/history.json (the graded record of published forecasts)

Works at any point of any season. The phase is read from the schedule:
  preseason   no league match played yet: the whole season is simulated
  regular     matches still to play: the rest of the season is simulated
  complete    every match played: the final table
  offseason   ESPN lists no matches
"""
from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from mls import crests as CR
from mls import explain as EXPLAIN
from mls import history as MH
from mls import market as MK
from mls.dixon_coles import wdl
from mls.ext import venue_city
from mls.insights import form, match_insights, record, team_log
from mls.league import rank, rank_key, table_from_results
from mls.site import top_scores

from . import fetch as F
from . import xg as XG
from .backtest import champ_priors, league_cfg
from .data import championship_gd, load_all
from .ext import load as load_ext
from .ext import market_cfg
from .paths import ARCHIVE, CONFIG, LOCKED, OUT, SITE
from .ratings import Params, walk
from .season import simulate
from .teams import link

EASTERN = ZoneInfo("America/New_York")
RECENT_DAYS = 4
AHEAD_DAYS = 8


def read_json(path, default=None):
    try:
        return json.loads(path.read_text()) if path.exists() else default
    except json.JSONDecodeError:
        return default


def rnd(x, n=4):
    return None if x is None else round(float(x), n)


def played(e):
    return e["state"] == "post" and e["home"]["score"] is not None and e["away"]["score"] is not None


def still_to_play(e):
    return not played(e) and "CANCEL" not in (e.get("status") or "") and "ABANDON" not in (e.get("status") or "")


def write_if_changed(path, obj, pretty=False):
    text = (json.dumps(obj, indent=1, sort_keys=True) if pretty
            else json.dumps(obj, ensure_ascii=False, separators=(",", ":"))) + "\n"
    if not path.exists() or path.read_text() != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def insight_table(m: pd.DataFrame) -> pd.DataFrame:
    """The columns the shared match notes expect."""
    t = m.copy()
    t["knockout"] = False
    for c in ("home_xg", "away_xg", "hp", "ap"):
        if c not in t:
            t[c] = np.nan
    return t


XG_EXAMPLES = [
    ("Penalty", "pen", "right", "none"),
    ("Shot from very close range", "vcr", "right", "pass"),
    ("Shot from the centre of the box, through ball", "cb", "right", "through"),
    ("Shot from the centre of the box", "cb", "right", "pass"),
    ("Header from very close range, from a cross", "vcr", "head", "cross"),
    ("Header from the centre of the box, from a corner", "cb", "head", "corner"),
    ("Shot from the side of the box", "side", "right", "pass"),
    ("Shot from outside the box", "out", "right", "pass"),
]


def xg_summary(model: dict | None) -> dict | None:
    """What the expected-goals model says about some everyday attempts, for the model notes."""
    if not model:
        return None
    rows = pd.DataFrame([{"zone": z, "body": b, "assist": a} for _, z, b, a in XG_EXAMPLES])
    p = XG.predict(rows, model)
    return {"attempts": model.get("attempts"), "goals": model.get("goals"), "seasons": model.get("seasons"),
            "examples": [{"label": lab, "xg": round(float(x), 3)} for (lab, *_), x in zip(XG_EXAMPLES, p)]}


def build_history(m: pd.DataFrame, archive: dict, abbr: dict, ctx_champ: dict, closed: list) -> None:
    """docs/premier-league/data/history.json: the published record and the held-out replay."""
    meta = read_json(OUT / "backtest_validation.json") or {}
    pv = read_json(CONFIG / "params_validation.json")
    xv = XG.load_model("xg_validation.json")
    if xv:                                   # the replay uses expected goals fit only on its training seasons
        m = XG.attach(m.drop(columns=[c for c in ("home_xg", "away_xg", "home_xg_even", "away_xg_even") if c in m]), xv)
    labels = sorted(m["season"].unique())
    out = {"published": sorted(archive.values(), key=lambda r: (r["date"], r["id"]))}
    if pv and meta:
        test = [s for s in labels if meta["test"][0] <= s <= meta["test"][1]]
        train = [s for s in labels if meta["train"][0] <= s <= meta["train"][1]]
        p = Params(**pv)
        _, lh, la = walk(m, p, champ=ctx_champ, closed=closed)
        from mls.dixon_coles import wdl_vec
        P = wdl_vec(lh, la, p.rho)
        rows = []
        k = m["played"].to_numpy() & m["season"].isin(test).to_numpy()
        for i in np.flatnonzero(k):
            r = m.iloc[i]
            rows.append([r["date"].tz_convert(EASTERN).strftime("%Y-%m-%d"), abbr.get(r["home_id"], r["home_id"]),
                         abbr.get(r["away_id"], r["away_id"]), round(float(P[i, 0]), 3), round(float(P[i, 1]), 3),
                         round(float(P[i, 2]), 3), round(float(lh[i]), 2), round(float(la[i]), 2),
                         int(r["hg"]), int(r["ag"]), "", r["season"]])
        out["replay"] = {"seasons": test, "train": [train[0], train[-1]] if train else None, "rows": rows}
        g = m[m["played"] & m["season"].isin(train)]
        n = len(g) or 1
        out["base"] = [round(float((g.hg > g.ag).sum() / n), 4), round(float((g.hg == g.ag).sum() / n), 4),
                       round(float((g.hg < g.ag).sum() / n), 4)]
        bench = read_json(OUT / "benchmark_validation.json")
        if bench:
            out["market"] = bench
    write_if_changed(SITE / "history.json", out)


def build(now: datetime | None = None, sims: int = 20000, write: bool = True) -> dict:
    now = now or datetime.now(timezone.utc)
    cfg = league_cfg()
    closed = cfg.get("no_crowds", [])
    p = Params(**read_json(CONFIG / "params.json", {}))
    sigma = float((read_json(CONFIG / "season.json", {}) or {}).get("sigma", 0.0))
    xgm = XG.load_model("xg.json")
    m = XG.attach(load_all(), xgm)
    labels = sorted(m["season"].unique())
    champ = champ_priors(labels)
    st, _, _ = walk(m, p, champ=champ, closed=closed)

    espn_teams = load_ext("espn_teams.json", []) or []
    crest_marks = load_ext("crests.json", {}) or {}
    standings = load_ext("espn_standings.json", []) or []
    cache = load_ext("espn_events.json", {}) or {}
    store = load_ext("espn_matches.json", {}) or {}
    info = cache.get("season") or {}
    events = sorted((cache.get("events") or {}).values(), key=lambda e: e["date"])

    # ---- clubs this season, linked to the model's names (football-data's)
    known = {t["id"]: t for t in espn_teams}
    for e in events:
        for side in ("home", "away"):
            known.setdefault(e[side]["id"], {"id": e[side]["id"], "abbr": e[side]["abbr"],
                                             "name": e[side]["abbr"], "short": e[side]["abbr"]})
    in_season = {e[s]["id"] for e in events for s in ("home", "away")} | {s["id"] for s in standings}
    model_names = sorted(set(m["home_id"]) | set(m["away_id"]))
    linked = link([known[e]["name"] for e in in_season], model_names)
    mid_of = {e: linked.get(known[e]["name"], f"espn-{e}") for e in in_season}
    ids = sorted(mid_of.values())
    espn_of = {mid_of[e]: known[e] for e in in_season}
    abbr = {t: espn_of[t]["abbr"] for t in ids}
    short = {t: (espn_of[t].get("short") or espn_of[t]["name"]) for t in ids}
    all_abbr = {t: t for t in model_names}
    all_abbr.update(abbr)

    # ---- a season ESPN has started that the history has not reached: seat it now
    # the season ESPN is on: its year is the year the season starts (2026 for 2026-27)
    label = F.label(int(info["year"])) if info.get("year") else (info.get("label") or (labels[-1] if labels else ""))
    if events and label and label not in labels:
        st = copy.deepcopy(st)
        st.new_season(label, ids, p, championship_gd(F.label(F.start_year(label) - 1)))
    lam = lambda h, a: st.lambdas(h, a, p)

    # ---- table: the league's own (with any deduction) when it agrees with the results on hand
    results = [(mid_of[e["home"]["id"]], mid_of[e["away"]["id"]], e["home"]["score"], e["away"]["score"])
               for e in events if played(e)]
    computed = table_from_results(results, ids, cfg)
    official = {}
    for s in standings:
        if s["id"] in mid_of:
            official[mid_of[s["id"]]] = {"played": s["played"], "w": s["wins"], "d": s["draws"], "l": s["losses"],
                                         "gf": s["gf"], "ga": s["ga"], "gd": s["gf"] - s["ga"], "pts": s["points"],
                                         "rank": s["rank"], "deduction": s.get("deduction", 0)}
    use_official = bool(official) and all(t in official and official[t]["played"] == computed[t]["played"] for t in ids)
    table = {t: (official[t] if use_official else computed[t]) for t in ids}
    order = sorted(ids, key=lambda t: (official[t]["rank"] or 99, t)) if use_official else rank(table, ids, cfg["tiebreakers"])
    remaining = [e for e in events if still_to_play(e)]
    phase = "offseason" if not events else "complete" if not remaining else "preseason" if not results else "regular"

    # ---- the simulation
    proj = {}
    if phase in ("preseason", "regular"):
        fixtures = [(mid_of[e["home"]["id"]], mid_of[e["away"]["id"]]) for e in remaining]
        base = {t: {"pts": table[t]["pts"], "w": table[t]["w"], "gf": table[t]["gf"], "ga": table[t]["ga"]} for t in ids}
        proj = simulate(ids, base, fixtures, lam, p.rho, cfg, n=sims, sigma=sigma)

    # ---- teams
    strength = {t: float(np.exp(st.mu + st.a.get(t, 0)) - np.exp(st.mu - st.d.get(t, 0))) for t in ids}
    power = {t: i + 1 for i, t in enumerate(sorted(ids, key=lambda t: -strength[t]))}
    season_start = pd.Timestamp(info["start"]).tz_localize("UTC") if info.get("start") else None
    mi = insight_table(m)
    this_season = mi if season_start is None else mi[mi["date"] >= season_start]
    teams = {}
    for t in ids:
        e = espn_of[t]
        gf, ga = float(np.exp(st.mu + st.a.get(t, 0))), float(np.exp(st.mu - st.d.get(t, 0)))
        log_all, log_now = team_log(mi, t), team_log(this_season, t)
        row = table.get(t, {})
        teams[abbr[t]] = {
            "abbr": abbr[t], "name": e["name"], "short": short[t], "color": e.get("color"), "alt": e.get("alt"),
            "logo": e.get("logo"), "logo_dark": e.get("logo_dark"), "crest_disc": CR.dim(e, crest_marks),
            "rank": order.index(t) + 1,
            "played": row.get("played", 0), "points": row.get("pts", 0), "w": row.get("w", 0), "d": row.get("d", 0),
            "l": row.get("l", 0), "gf": row.get("gf", 0), "ga": row.get("ga", 0), "gd": row.get("gd", 0),
            "deduction": row.get("deduction", 0) or 0,
            "xgf": rnd(gf, 3), "xga": rnd(ga, 3), "net": rnd(gf - ga, 3), "power": power[t],
            "form": form(log_all, short), "home": record(log_now[log_now.ha == "H"]),
            "away": record(log_now[log_now.ha == "A"]),
        }

    data_through = m.loc[m["played"], "date"].max().tz_convert(EASTERN).strftime("%Y-%m-%d")
    out = {
        "league": {"key": "epl", "name": cfg.get("name", "Premier League"), "espn": "eng.1"},
        "season": {"label": label.replace("-", "–") if label else "", "phase": phase, "start": info.get("start"),
                   "end": info.get("end"), "league_left": len(remaining), "league_played": len(results)},
        "data_through": data_through,
        "model": {"mu": rnd(st.mu), "home": rnd(st.home), "rho": rnd(p.rho), "sims": sims, "sigma": rnd(sigma, 3),
                  "first_season": labels[0] if labels else None, "seasons": len(labels),
                  "matches": int(m["played"].sum()), "params": {k: rnd(v, 4) for k, v in p.to_dict().items()},
                  "fit": read_json(CONFIG / "fit.json"), "xg": xg_summary(xgm)},
        "rules": {"tiebreakers": cfg["tiebreakers"], "points": cfg["points"], "places": cfg.get("places", []),
                  "tiebreak_note": cfg.get("tiebreak_note")},
        "teams": teams,
        "standings": {"": [abbr[t] for t in order]},
    }
    odds = []
    for t in ids:
        pr = proj.get(t)
        if not pr:
            continue
        row = {"team": abbr[t], "proj_pts": rnd(pr["proj_pts"], 1), "proj_gd": rnd(pr["proj_gd"], 1),
               "pts_lo": rnd(pr["pts_lo"], 0), "pts_hi": rnd(pr["pts_hi"], 0),
               "pos": [rnd(x, 4) for x in pr["pos"]]}
        for pl in cfg.get("places", []):
            row[pl["key"]] = rnd(pr[pl["key"]])
        odds.append(row)
    out["odds"] = sorted(odds, key=lambda r: (-r["proj_pts"], r["team"]))

    # ---- matches: recent results and what is coming up
    mcfg = market_cfg()
    pm = load_ext("polymarket.json", {}) or {}
    found, codes = pm.get("events", {}), pm.get("codes", {})
    mcfgc = {**mcfg, "codes": codes}
    locked = read_json(LOCKED, {}) or {}
    nowts = pd.Timestamp(now)
    upcoming = [e for e in events if still_to_play(e) and pd.Timestamp(e["date"]) > nowts - pd.Timedelta(hours=4)]
    horizon = nowts + pd.Timedelta(days=AHEAD_DAYS)
    if upcoming:
        first_local = pd.Timestamp(upcoming[0]["date"]).tz_convert(EASTERN).normalize()
        horizon = max(horizon, (first_local + pd.Timedelta(days=4)).tz_convert("UTC"))
    window = [e for e in events if (pd.Timestamp(e["date"]) >= nowts - pd.Timedelta(days=RECENT_DAYS) or e["state"] == "in")
              and pd.Timestamp(e["date"]) <= horizon]
    ranks = {t: {"net": power[t], "of": len(ids)} for t in ids}
    matches = []
    for e in window:
        H, A = mid_of[e["home"]["id"]], mid_of[e["away"]["id"]]
        hab, aab = abbr[H], abbr[A]
        kickoff = pd.Timestamp(e["date"])
        fc = locked.get(e["id"])
        if e["state"] == "pre" and kickoff > nowts:
            lh, la = lam(H, A)
            hw, dr, aw = wdl(lh, la, p.rho)
            fc = {"home_win": rnd(hw), "draw": rnd(dr), "away_win": rnd(aw), "home_xg": rnd(lh, 2),
                  "away_xg": rnd(la, 2), "scores": top_scores(lh, la, p.rho), "knockout": False,
                  "data_through": data_through}
            prev = locked.get(e["id"]) or {}
            same = {k: v for k, v in prev.items() if k not in ("made", "why")} == fc
            fc["made"] = prev.get("made") if same and prev.get("made") else now.isoformat(timespec="minutes")
            fc["why"] = EXPLAIN.breakdown(st, p, H, A, False, True, None)
            locked[e["id"]] = fc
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
        mk = MK.links(mcfgc, found, MK.match_slug(mcfgc, e["date"], hab, aab))
        matches.append({
            "id": e["id"], "date": e["date"], "day": kickoff.tz_convert(EASTERN).strftime("%Y-%m-%d"),
            "round": "RS", "round_name": cfg.get("name", "Premier League"), "knockout": False, "conference": "",
            "venue": e["venue"], "city": venue_city(e["venue"], e["city"]), "home": hab, "away": aab,
            "state": e["state"], "status": e["status"], "score": [e["home"]["score"], e["away"]["score"]],
            "pens": [None, None], "winner": hab if e["home"]["winner"] else aab if e["away"]["winner"] else None,
            "details": [{**d, "team": abbr.get(mid_of.get(d["team"]))} for d in e["details"]],
            "forecast": fc, "lineups": lineups, "leaders": leaders,
            "insights": match_insights(mi, H, A, short, kickoff, leaders, {"home": ranks[H], "away": ranks[A]})
            if e["state"] != "post" else [],
            "availability": {"published": False},
            "market": mk,
        })
    if write:
        write_if_changed(LOCKED, locked, pretty=True)
    out["matches"] = matches

    # ---- the graded record and the held-out replay
    espn_abbr = {k: v["abbr"] for k, v in known.items()}
    archive = MH.update_archive(events, locked, espn_abbr, out["season"]["label"],
                                {e["id"]: "Premier League" for e in events}, ARCHIVE) if write \
        else read_json(ARCHIVE, {}) or {}
    if write:
        build_history(m, archive, all_abbr, champ, closed)
    if mcfg.get("provider"):
        out["market"] = {"provider": mcfg["provider"], "note": mcfg.get("display_note"), "prices": mcfg.get("prices")}
    for name, key in (("calibration_validation", "calibration"), ("ablation_validation", "ablation")):
        f = OUT / f"{name}.csv"
        if f.exists():
            out[key] = json.loads(pd.read_csv(f).round(4).to_json(orient="records"))
    meta = read_json(OUT / "backtest_validation.json")
    if meta:
        out["validation"] = meta
    bench = read_json(OUT / "benchmark_validation.json")
    if bench:
        out["benchmark"] = bench

    old = read_json(SITE / "forecast.json", {}) or {}
    stamp = now.isoformat(timespec="minutes")
    if {k: v for k, v in old.items() if k != "updated"} == json.loads(json.dumps(out)):
        out = {"updated": old.get("updated", stamp), **out}
    else:
        out = {"updated": stamp, **out}
        if write:
            write_if_changed(SITE / "forecast.json", out)
    return out
