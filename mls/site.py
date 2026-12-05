"""Build the site's data file from the model, the match history and the ESPN snapshots.

Reads   data/raw (match history), data/ext (schedule, seeds, lineups), config/
Writes  docs/data/forecast.json and data/locked.json (pre-match forecasts, frozen at kickoff)
"""
from __future__ import annotations

import json
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from .data import load_all
from .dixon_coles import score_matrix, wdl
from .fetch import DATA_DIR
from .insights import form, match_insights, record, team_log
from .playoffs import (ET_FATIGUE, ET_SHARE, SHOOTOUT_HOME, Bracket, best_of_three, match_advance,
                       simulate_playoffs, single_match)
from .ratings import Params, walk

ROOT = Path(__file__).resolve().parent.parent
EXT = ROOT / "data" / "ext"
CONFIG = ROOT / "config"
OUT = ROOT / "output"
SITE = ROOT / "docs" / "data"
LOCKED = ROOT / "data" / "locked.json"
EASTERN = ZoneInfo("America/New_York")
FIRST_SEASON = 2013
ROUND_NAMES = {"WC": "Wild Card", "R1": "Round One", "SF": "Conference Semifinal",
               "CF": "Conference Final", "Final": "MLS Cup"}
ALIASES = {"new york red bulls": "red bull new york", "los angeles fc": "lafc"}


def read_json(path: Path, default=None):
    return json.loads(path.read_text()) if path.exists() else default


def norm(name: str) -> str:
    s = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode().lower()
    s = " ".join(re.sub(r"[^a-z0-9 ]", " ", s).split())
    s = ALIASES.get(s, s)
    return " ".join(t for t in s.split() if t not in {"fc", "sc", "cf"})


def link_teams(asa: pd.DataFrame, espn: list[dict], current: set[str]) -> dict[str, dict]:
    """ASA team id -> ESPN team record, matched on normalised club names."""
    by_name = {norm(t["name"]): t for t in espn}
    out, missing = {}, []
    for r in asa[asa.team_id.isin(current)].itertuples(index=False):
        t = by_name.get(norm(r.team_name))
        if t is None:
            missing.append(r.team_name)
        else:
            out[r.team_id] = t
    if missing or len({t["id"] for t in out.values()}) != len(out):
        raise ValueError(f"could not match teams between sources: {missing}")
    return out


def rnd(x, n=4):
    return None if x is None else round(float(x), n)


# -------------------------------------------------------------------- bracket

def derive_bracket(events: dict, seeds: dict[str, list[str]], points: dict[str, float]) -> dict:
    """Work out every playoff slot from the seeds and the results so far.

    Fixed bracket per conference: 8 v 9, then 1 v (8/9), 4 v 5, 2 v 7, 3 v 6;
    semifinals pair the first two and the last two; then the conference final.
    """
    evs = sorted(events.values(), key=lambda e: e["date"])

    def slot(conf, rnd_, key, a, b, best_of=1):
        s = {"key": key, "round": rnd_, "conference": conf, "teams": [a, b], "best_of": best_of,
             "games": [], "wins": [0, 0], "agg": [0, 0], "winner": None, "host": a}
        if not (a and b):
            return s
        for e in evs:
            if e["round"] != rnd_ or {e["home"]["id"], e["away"]["id"]} != {a, b}:
                continue
            A, B = (e["home"], e["away"]) if e["home"]["id"] == a else (e["away"], e["home"])
            s["games"].append({"id": e["id"], "date": e["date"], "state": e["state"],
                               "home": e["home"]["id"], "score": [A["score"], B["score"]],
                               "pens": [A["pens"], B["pens"]]})
            if e["state"] == "post":
                s["agg"][0] += A["score"] or 0
                s["agg"][1] += B["score"] or 0
                if A["winner"]:
                    s["wins"][0] += 1
                elif B["winner"]:
                    s["wins"][1] += 1
        need = best_of // 2 + 1
        if s["wins"][0] >= need:
            s["winner"] = a
        elif s["wins"][1] >= need:
            s["winner"] = b
        if best_of == 1 and s["games"]:
            s["host"] = s["games"][-1]["home"]
        return s

    out = {"East": {}, "West": {}}
    finalists = {}
    for conf in ("East", "West"):
        c = conf[0]
        s = seeds[conf]
        seed_of = {t: i + 1 for i, t in enumerate(s)}
        order = lambda x, y: (x, y) if seed_of[x] < seed_of[y] else (y, x)
        wc = slot(conf, "WC", f"{c}-WC", s[7], s[8])
        r1 = []
        for hi, lo in ((s[0], wc["winner"]), (s[3], s[4]), (s[1], s[6]), (s[2], s[5])):
            key = f"{c}-R1-{seed_of[hi]}v{seed_of[lo] if lo else '8/9'}"
            r1.append(slot(conf, "R1", key, hi, lo, best_of=3))
        sf = []
        for x, y in ((r1[0], r1[1]), (r1[2], r1[3])):
            a, b = x["winner"], y["winner"]
            if a and b:
                a, b = order(a, b)
                key = f"{c}-SF-{seed_of[a]}v{seed_of[b]}"
            else:
                key = f"{c}-SF-{len(sf)}"
            sf.append(slot(conf, "SF", key, a, b))
        a, b = sf[0]["winner"], sf[1]["winner"]
        if a and b:
            a, b = order(a, b)
        cf = slot(conf, "CF", f"{c}-CF", a, b)
        out[conf] = {"WC": wc, "R1": r1, "SF": sf, "CF": cf}
        finalists[conf] = cf["winner"]
    e, w = finalists["East"], finalists["West"]
    if e and w and points.get(w, 0) > points.get(e, 0):
        e, w = w, e
    out["Final"] = slot("", "Final", "MLS-Cup", e, w)
    return out


def sim_inputs(br: dict) -> tuple[dict, dict]:
    """Decided results and in-progress series, keyed the way the simulator expects."""
    decided, series = {}, {}
    for conf in ("East", "West"):
        b = br[conf]
        for s in [b["WC"], *b["R1"], *b["SF"], b["CF"]]:
            if s["winner"]:
                decided[s["key"]] = s["winner"]
            elif s["round"] == "R1" and sum(s["wins"]):
                series[s["key"]] = tuple(s["wins"])
    if br["Final"]["winner"]:
        decided["MLS-Cup"] = br["Final"]["winner"]
    return decided, series


# ---------------------------------------------------------------------- build

def top_scores(lh: float, la: float, rho: float, k: int = 5) -> list[dict]:
    P = score_matrix(lh, la, rho)
    idx = np.argsort(P.ravel())[::-1][:k]
    return [{"h": int(i // P.shape[1]), "a": int(i % P.shape[1]), "p": rnd(P.ravel()[i])} for i in idx]


def build(now: datetime | None = None, sims: int = 20000, write: bool = True) -> dict:
    now = now or datetime.now(timezone.utc)
    p = Params(**read_json(CONFIG / "params.json", {}))
    asa_teams = pd.read_csv(DATA_DIR / "teams.csv")
    seasons = sorted(int(d.name) for d in DATA_DIR.iterdir() if d.is_dir() and d.name.isdigit())
    season = seasons[-1]
    m = load_all(range(FIRST_SEASON, season + 1))
    st, _, _ = walk(m, p)
    cur = m[m["season"] == season]
    current = set(cur.home_id) | set(cur.away_id)

    espn_teams = read_json(EXT / "espn_teams.json", [])
    standings = read_json(EXT / "espn_standings.json", [])
    cache = read_json(EXT / "espn_events.json", {"events": {}})
    store = read_json(EXT / "espn_matches.json", {})
    link = link_teams(asa_teams, espn_teams, current)          # ASA id -> ESPN team
    asa_of = {t["id"]: a for a, t in link.items()}             # ESPN id -> ASA id
    abbr_of = {t["id"]: t["abbr"] for t in espn_teams}         # ESPN id -> abbreviation
    short_asa = {a: t["short"] for a, t in link.items()}       # ASA id -> display name
    stand = {s["id"]: s for s in standings}

    # ---- teams
    order = sorted(current, key=lambda t: -(np.exp(st.mu + st.a.get(t, 0)) - np.exp(st.mu - st.d.get(t, 0))))
    power = {t: i + 1 for i, t in enumerate(order)}
    managers = pd.read_csv(DATA_DIR / "managers.csv") if (DATA_DIR / "managers.csv").exists() else None
    raw_games = pd.read_csv(DATA_DIR / str(season) / "games.csv").sort_values("date_time_utc")
    coach = {}
    if managers is not None and {"manager_id", "manager_name"} <= set(managers.columns) \
            and {"home_manager_id", "away_manager_id"} <= set(raw_games.columns):
        mname = dict(zip(managers["manager_id"], managers["manager_name"]))
        for r in raw_games[raw_games["status"] == "FullTime"].itertuples(index=False):
            for tid, mid in ((r.home_team_id, r.home_manager_id), (r.away_team_id, r.away_manager_id)):
                if isinstance(mname.get(mid), str):
                    coach[tid] = mname[mid]

    logs = {t: team_log(cur, t) for t in current}
    teams = {}
    for a_id, t in link.items():
        s = stand.get(t["id"], {})
        gf, ga = float(np.exp(st.mu + st.a.get(a_id, 0))), float(np.exp(st.mu - st.d.get(a_id, 0)))
        log = logs[a_id]
        teams[t["abbr"]] = {
            "abbr": t["abbr"], "name": t["name"], "short": t["short"],
            "color": t.get("color"), "alt": t.get("alt"), "logo": t.get("logo"), "logo_dark": t.get("logo_dark"),
            "conference": s.get("conference"), "rank": s.get("rank"),
            "seed": s.get("rank") if s.get("rank") and s["rank"] <= 9 else None,
            "points": s.get("points"), "w": s.get("wins"), "d": s.get("draws"), "l": s.get("losses"),
            "xgf": rnd(gf, 3), "xga": rnd(ga, 3), "net": rnd(gf - ga, 3), "power": power[a_id],
            "form": form(log, short_asa), "home": record(log[log.ha == "H"]), "away": record(log[log.ha == "A"]),
            "coach": coach.get(a_id),
        }

    out = {
        "season": season,
        "data_through": cur.loc[cur["played"], "date"].max().tz_convert(EASTERN).strftime("%Y-%m-%d"),
        "model": {"mu": rnd(st.mu), "home": rnd(st.home), "rho": rnd(p.rho), "et_share": rnd(ET_SHARE),
                  "et_fatigue": ET_FATIGUE, "shootout_home": SHOOTOUT_HOME, "sims": sims},
        "teams": teams,
    }

    # ---- playoffs
    seeds = {c: [s["id"] for s in standings if s["conference"] == c and s["rank"] <= 9] for c in ("East", "West")}
    reg_left = int((~cur["knockout"] & ~cur["played"]).sum())
    playoffs_on = reg_left == 0 and all(len(v) == 9 for v in seeds.values())
    matches = []
    if playoffs_on:
        pts = {s["id"]: s["points"] + s["wins"] / 100 for s in standings}
        br = derive_bracket(cache["events"], seeds, pts)
        decided, series = sim_inputs(br)
        to_asa = lambda ids: [asa_of[i] for i in ids]
        bracket = Bracket(to_asa(seeds["East"]), to_asa(seeds["West"]),
                          {asa_of[i]: v for i, v in pts.items() if i in asa_of},
                          {k: asa_of[v] for k, v in decided.items()}, series)
        po = simulate_playoffs(st, p, bracket, n=sims)
        seed_of = {i: n + 1 for c in seeds.values() for n, i in enumerate(c)}

        def pack(s):
            a, b = s["teams"]
            prob = None
            if a and b and not s["winner"]:
                A, B = asa_of[a], asa_of[b]
                if s["round"] == "R1":
                    pa = best_of_three(st, p, A, B, tuple(s["wins"]))
                else:
                    host = s["host"] or a
                    ph = single_match(st, p, asa_of[host], B if host == a else A, extra_time=s["round"] != "WC")
                    pa = ph if host == a else 1 - ph
                prob = [rnd(pa), rnd(1 - pa)]
            return {"key": s["key"], "round": s["round"], "best_of": s["best_of"],
                    "teams": [abbr_of.get(a), abbr_of.get(b)],
                    "seeds": [seed_of.get(a), seed_of.get(b)],
                    "wins": s["wins"], "agg": s["agg"], "winner": abbr_of.get(s["winner"]),
                    "host": abbr_of.get(s["host"]), "prob": prob,
                    "games": [{**g, "home": abbr_of.get(g["home"])} for g in s["games"]]}

        out["bracket"] = {c: {"WC": pack(br[c]["WC"]), "R1": [pack(s) for s in br[c]["R1"]],
                              "SF": [pack(s) for s in br[c]["SF"]], "CF": pack(br[c]["CF"])}
                          for c in ("East", "West")}
        out["bracket"]["Final"] = pack(br["Final"])
        out_ids = set()   # teams that lost a decided slot
        for c in ("East", "West"):
            for s in [br[c]["WC"], *br[c]["R1"], *br[c]["SF"], br[c]["CF"]]:
                if s["winner"]:
                    out_ids |= {t for t in s["teams"] if t and t != s["winner"]}
        if br["Final"]["winner"]:
            out_ids |= {t for t in br["Final"]["teams"] if t != br["Final"]["winner"]}
        alive = {asa_of[i] for c in seeds.values() for i in c} - {asa_of[i] for i in out_ids}
        odds = []
        for a_id, v in po.items():
            t = link[a_id]
            if v["R1"] == 0:
                continue  # lost the Wild Card
            odds.append({"team": t["abbr"], "seed": seed_of[t["id"]], "conference": stand[t["id"]]["conference"],
                         "alive": a_id in alive, **{k: rnd(v[k]) for k in ("SF", "CF", "Final", "Champion")}})
        out["odds"] = sorted(odds, key=lambda r: (-r["Champion"], -r["Final"], -r["CF"], -r["SF"], r["seed"]))
        for abbr, t in teams.items():
            t["alive"] = any(o["team"] == abbr and o["alive"] for o in odds)

        # ---- matches: upcoming and the last few days
        avail = read_json(CONFIG / "availability.json", {})
        market = read_json(CONFIG / "market.json", {})
        prices = read_json(EXT / "market.json", {}) if market.get("enabled") else {}
        locked = read_json(LOCKED, {})
        slot_of = {g["id"]: s for c in ("East", "West") for s in
                   [br[c]["WC"], *br[c]["R1"], *br[c]["SF"], br[c]["CF"]] for g in s["games"]}
        slot_of.update({g["id"]: br["Final"] for g in br["Final"]["games"]})
        events = sorted(cache["events"].values(), key=lambda e: e["date"])
        ranks = {a: {"net": power[a], "of": len(current)} for a in current}
        for e in events:
            kickoff = pd.Timestamp(e["date"])
            if e["home"]["id"] not in asa_of or e["away"]["id"] not in asa_of:
                continue
            if e["state"] == "post" and kickoff < pd.Timestamp(now) - pd.Timedelta(days=4):
                continue
            H, A = asa_of[e["home"]["id"]], asa_of[e["away"]["id"]]
            hab, aab = abbr_of[e["home"]["id"]], abbr_of[e["away"]["id"]]
            fc = locked.get(e["id"])
            if e["state"] == "pre" and kickoff > pd.Timestamp(now):
                lh, la = st.lambdas(H, A, p)
                hw, dr, aw = wdl(lh, la, p.rho)
                extra = e["round"] in ("SF", "CF", "Final")
                win = match_advance(lh, la, p.rho, extra_time=extra)
                s = slot_of.get(e["id"])
                adv = win
                if s and s["round"] == "R1":
                    hi = asa_of[s["teams"][0]]
                    series_p = best_of_three(st, p, hi, asa_of[s["teams"][1]], tuple(s["wins"]))
                    adv = series_p if hi == H else 1 - series_p
                fc = {"home_win": rnd(hw), "draw": rnd(dr), "away_win": rnd(aw),
                      "home_xg": rnd(lh, 2), "away_xg": rnd(la, 2),
                      "home_match": rnd(win), "away_match": rnd(1 - win),
                      "home_advance": rnd(adv), "away_advance": rnd(1 - adv),
                      "extra_time": extra, "scores": top_scores(lh, la, p.rho),
                      "data_through": out["data_through"]}
                locked[e["id"]] = fc
            local = kickoff.tz_convert(EASTERN)
            info = store.get(e["id"], {})
            lineups = {}
            for side, tid in (("home", e["home"]["id"]), ("away", e["away"]["id"])):
                lu = (info.get("lineups") or {}).get(side)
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
                                         "from": {"opp": abbr_of.get(opp), "ha": "H" if ps == "home" else "A",
                                                  "date": pd.Timestamp(prev["date"]).tz_convert(EASTERN).strftime("%Y-%m-%d")}}
                        break
            leaders = {"home": (info.get("leaders") or {}).get(e["home"]["id"], []),
                       "away": (info.get("leaders") or {}).get(e["away"]["id"], [])}
            day = local.strftime("%Y-%m-%d")
            covered = day in (avail.get("covers") or [])
            suffix = (market.get("event_suffix") or {}).get(e["id"])
            mk = {"provider": market.get("provider"), "note": market.get("display_note")}
            links = market.get("links") or {}
            if suffix and links.get("event"):
                mk["url"] = links["event"].format(series=(market.get("series") or {}).get("advance", ""), suffix=suffix)
            elif links.get("series"):
                mk["url"] = links["series"].format(series=(market.get("series") or {}).get("advance", "").lower())
            if prices and suffix:
                for kind in ("advance", "game"):
                    ev_t = f"{(market.get('series') or {}).get(kind)}-{suffix}"
                    quote = (prices.get("series", {}).get(kind) or {}).get(ev_t)
                    if quote:
                        mk[kind] = quote
                mk["fetched"] = prices.get("fetched")
            matches.append({
                "id": e["id"], "date": e["date"], "day": day, "round": e["round"],
                "round_name": ROUND_NAMES.get(e["round"], e["round"]), "conference": e["conference"],
                "venue": e["venue"], "city": e["city"], "home": hab, "away": aab,
                "state": e["state"], "status": e["status"],
                "score": [e["home"]["score"], e["away"]["score"]], "pens": [e["home"]["pens"], e["away"]["pens"]],
                "winner": hab if e["home"]["winner"] else aab if e["away"]["winner"] else None,
                "details": [{**d, "team": abbr_of.get(d["team"])} for d in e["details"]],
                "forecast": fc, "lineups": lineups, "leaders": leaders,
                "insights": match_insights(m, H, A, short_asa, kickoff, leaders,
                                           {"home": ranks[H], "away": ranks[A]}) if e["state"] != "post" else [],
                "availability": {"published": covered, "source": avail.get("source"), "url": avail.get("url"),
                                 "updated": avail.get("updated"),
                                 "home": (avail.get("teams") or {}).get(hab, []) if covered else [],
                                 "away": (avail.get("teams") or {}).get(aab, []) if covered else []},
                "market": mk,
            })
        if write:
            LOCKED.write_text(json.dumps(locked, indent=1, sort_keys=True) + "\n")
    out["matches"] = matches
    mcfg = read_json(CONFIG / "market.json", {})
    if mcfg.get("provider"):
        out["market"] = {"provider": mcfg["provider"], "note": mcfg.get("display_note"),
                         "cup_url": (mcfg.get("links") or {}).get("cup")}

    for name, key in (("calibration_validation", "calibration"), ("ablation_validation", "ablation")):
        f = OUT / f"{name}.csv"
        if f.exists():
            out[key] = json.loads(pd.read_csv(f).round(4).to_json(orient="records"))

    text_old = read_json(SITE / "forecast.json", {})
    stamp = now.isoformat(timespec="minutes")
    if {k: v for k, v in text_old.items() if k != "updated"} == json.loads(json.dumps(out)):
        out = {"updated": text_old.get("updated", stamp), **out}   # nothing changed: keep the old stamp
    else:
        out = {"updated": stamp, **out}
        if write:
            SITE.mkdir(parents=True, exist_ok=True)
            (SITE / "forecast.json").write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n")
    return out
