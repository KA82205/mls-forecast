"""MLS model command line.

  python run.py fetch 2013-2026        download / refresh seasons from ASA
  python run.py fit                    fit parameters on past seasons, write config/params.json
  python run.py backtest               scores, calibration and ablation on held-out seasons
  python run.py forecast 2026          ratings, upcoming match odds, season + playoff odds
"""
from __future__ import annotations

import argparse
import json
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

from mls import backtest as bt
from mls.data import load_all, team_names
from mls.dixon_coles import wdl
from mls.playoffs import Bracket, match_advance, simulate_playoffs
from mls.ratings import FIT_KEYS, Params, walk
from mls.simulate import conferences, simulate_season, standings

ROOT = Path(__file__).resolve().parent
PARAMS = ROOT / "config" / "params.json"
OUT = ROOT / "output"
FIRST, TRAIN_END, LAST = 2013, 2022, 2026


def load_params() -> Params:
    return Params(**json.loads(PARAMS.read_text())) if PARAMS.exists() else Params()


def seasons_range(a, b):
    return list(range(a, b + 1))


def cmd_fit(args):
    m = load_all(seasons_range(FIRST, args.train_end))
    p = bt.fit(m, seasons_range(FIRST, args.train_end), maxiter=args.maxiter)
    PARAMS.write_text(json.dumps(p.to_dict(), indent=2))
    # a fair test of the pressure index: refit with it switched off
    keys = [k for k in FIT_KEYS if k != "w_press"]
    p_np = bt.fit(m, seasons_range(FIRST, args.train_end), p0=replace(p, w_press=0.0),
                  keys=keys, maxiter=args.maxiter)
    (ROOT / "config" / "params_no_pressure.json").write_text(json.dumps(p_np.to_dict(), indent=2))
    print(json.dumps(p.to_dict(), indent=2))


def cmd_backtest(args):
    test = seasons_range(args.train_end + 1, LAST)
    m = load_all(seasons_range(FIRST, LAST))
    p = load_params()
    OUT.mkdir(exist_ok=True)
    P = bt.predict(m, p)
    mask = bt.scoreable(m) & m["season"].isin(test).to_numpy()
    Y = bt.outcomes(m)
    summary = bt.metrics(P[mask], Y[mask])
    cal = bt.calibration(P[mask], Y[mask])
    abl = bt.ablation(m, p, test)
    np_path = ROOT / "config" / "params_no_pressure.json"
    if np_path.exists():
        abl.loc["refit without pressure"] = bt.evaluate(m, Params(**json.loads(np_path.read_text())), test)
    cal.to_csv(OUT / "calibration.csv", index=False)
    abl.to_csv(OUT / "ablation.csv")
    pd.set_option("display.width", 160)
    print(f"held-out seasons {test[0]}-{test[-1]}")
    print(pd.Series(summary).round(4).to_string())
    print("\ncalibration\n", cal.round(3).to_string(index=False))
    print("\nablation (lower log_loss / rps is better)\n",
          abl[["games", "log_loss", "brier", "rps", "pred_draw", "act_draw"]].round(4).to_string())


def next_matches(br: Bracket, st, p, names) -> list[dict]:
    """The playoff matches whose two teams are known but not yet played."""
    dec = br.decided or {}
    out = []

    def add(stage, conf, host, vis, seed_of):
        lh, la = st.lambdas(host, vis, p)
        h, d, a = wdl(lh, la, p.rho)
        adv = match_advance(lh, la, p.rho, extra_time=True)
        out.append({"stage": stage, "conference": conf,
                    "home": names.get(host, host), "away": names.get(vis, vis),
                    "home_seed": seed_of[host], "away_seed": seed_of[vis],
                    "home_xg": round(lh, 2), "away_xg": round(la, 2),
                    "home_win": h, "draw": d, "away_win": a,
                    "home_advance": adv, "away_advance": 1 - adv})

    finalists = []
    for conf, seeds in (("E", br.east), ("W", br.west)):
        seed_of = {t: i + 1 for i, t in enumerate(seeds)}
        name = "East" if conf == "E" else "West"
        wc = dec.get(f"{conf}-WC")
        r1 = [dec.get(f"{conf}-R1-{a}v{b}") for a, b in
              ((1, seed_of.get(wc, 9)), (4, 5), (2, 7), (3, 6))]
        semis = []
        for a, b in ((r1[0], r1[1]), (r1[2], r1[3])):
            if not (a and b):
                semis.append(None)
                continue
            host, vis = (a, b) if seed_of[a] < seed_of[b] else (b, a)
            key = f"{conf}-SF-{seed_of[host]}v{seed_of[vis]}"
            if key in dec:
                semis.append(dec[key])
            else:
                add("Conference Semifinal", name, host, vis, seed_of)
                semis.append(None)
        if all(semis):
            a, b = semis
            host, vis = (a, b) if seed_of[a] < seed_of[b] else (b, a)
            if f"{conf}-CF" in dec:
                finalists.append(dec[f"{conf}-CF"])
            else:
                add("Conference Final", name, host, vis, seed_of)
    if len(finalists) == 2 and "MLS-Cup" not in dec:
        e, w = finalists
        host, vis = (e, w) if br.points.get(e, 0) >= br.points.get(w, 0) else (w, e)
        seed_of = {t: i + 1 for lst in (br.east, br.west) for i, t in enumerate(lst)}
        add("MLS Cup", "", host, vis, seed_of)
    return out


def cmd_forecast(args):
    season = args.season
    m = load_all(seasons_range(FIRST, season))
    p = load_params()
    names = team_names()
    st, _, _ = walk(m, p)
    cur = m[m["season"] == season]
    OUT.mkdir(exist_ok=True)

    teams = sorted(set(cur.home_id) | set(cur.away_id))
    ratings = pd.DataFrame({
        "team": [names.get(t, t) for t in teams],
        "attack": [st.a.get(t, 0) for t in teams],
        "defense": [st.d.get(t, 0) for t in teams],
    })
    ratings["net"] = ratings.attack + ratings.defense
    ratings = ratings.sort_values("net", ascending=False)

    upcoming = cur[~cur["played"]].head(args.upcoming)
    rows = []
    for r in upcoming.itertuples(index=False):
        lh, la = st.lambdas(r.home_id, r.away_id, p)
        h, d, a = wdl(lh, la, p.rho)
        rows.append({"date": str(r.date.date()), "home": names.get(r.home_id, r.home_id),
                     "away": names.get(r.away_id, r.away_id), "home_xg": round(lh, 2),
                     "away_xg": round(la, 2), "home_win": h, "draw": d, "away_win": a,
                     "knockout": bool(r.knockout)})

    result = {"season": season, "params": p.to_dict() | {"mu_now": st.mu, "home_now": st.home},
              "ratings": ratings.round(4).to_dict("records"), "upcoming": rows}

    reg_left = (~cur["knockout"] & ~cur["played"]).sum()
    conf_of = conferences(season, names)
    if reg_left > 0:
        sim = simulate_season(cur, st, p, conf_of, n=args.sims)
        sim.index = [names.get(t, t) for t in sim.index]
        result["season_sim"] = sim.round(4).reset_index(names="team").to_dict("records")
    elif args.bracket:
        br = json.loads(Path(args.bracket).read_text())

        def id_of(name):
            # exact name first, then a unique partial match on ASA's team names
            exact = [k for k, v in names.items() if str(v).lower() == name.lower()]
            part = [k for k, v in names.items() if name.lower() in str(v).lower()]
            hits = [k for k in exact or part if k in teams] or exact or part
            return hits[0] if hits else name

        conv = lambda xs: [id_of(x) for x in xs]
        reg = cur[~cur["knockout"] & cur["played"]]
        pts = standings(reg)["pts"].to_dict() if len(reg) else {}
        bracket = Bracket(conv(br["east"]), conv(br["west"]), pts,
                          {k: id_of(v) for k, v in br.get("decided", {}).items()},
                          {k: tuple(v) for k, v in br.get("series", {}).items()})
        po = simulate_playoffs(st, p, bracket, n=args.sims)
        result["playoffs"] = {names.get(t, t): v for t, v in po.items()}
        result["seeds"] = {names.get(t, t): i + 1 for lst in (bracket.east, bracket.west)
                           for i, t in enumerate(lst)}
        result["conference"] = {names.get(t, t): c for c, lst in (("East", bracket.east),
                                ("West", bracket.west)) for t in lst}
        result["next_matches"] = next_matches(bracket, st, p, names)

    result["updated"] = pd.Timestamp.now(tz="UTC").isoformat(timespec="minutes")
    result["last_game"] = str(cur.loc[cur["played"], "date"].max().date()) if cur["played"].any() else None
    # model-check numbers for the site: held-out calibration and ablation
    for name in ("calibration_validation", "ablation_validation"):
        f = OUT / f"{name}.csv"
        if f.exists():
            result[name] = pd.read_csv(f).round(4).to_dict("records")
    text = json.dumps(result, indent=2, default=float)
    (OUT / f"forecast_{season}.json").write_text(text)
    site = ROOT / "docs" / "data"
    site.mkdir(parents=True, exist_ok=True)
    (site / "forecast.json").write_text(text)
    print(ratings.head(10).round(3).to_string(index=False))
    if rows:
        print(pd.DataFrame(rows).round(3).to_string(index=False))
    if "playoffs" in result:
        print(pd.DataFrame(result["playoffs"]).T.sort_values("Champion", ascending=False)
              .round(3).to_string())


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch"); f.add_argument("seasons", nargs="+")
    ft = sub.add_parser("fit"); ft.add_argument("--train-end", type=int, default=TRAIN_END)
    ft.add_argument("--maxiter", type=int, default=400)
    b = sub.add_parser("backtest"); b.add_argument("--train-end", type=int, default=TRAIN_END)
    fc = sub.add_parser("forecast"); fc.add_argument("season", type=int)
    fc.add_argument("--sims", type=int, default=10000)
    fc.add_argument("--upcoming", type=int, default=20)
    fc.add_argument("--bracket", help="JSON file with seeds/decided results for an in-progress playoff")
    a = ap.parse_args()
    if a.cmd == "fetch":
        import sys
        from mls import fetch
        sys.argv = ["fetch", *a.seasons]
        fetch.fetch_teams()
        seasons = []
        for tok in a.seasons:
            lo, _, hi = tok.partition("-")
            seasons += seasons_range(int(lo), int(hi or lo))
        for s in seasons:
            print(f"fetching {s} ...", flush=True)
            fetch.save_season(s, fetch.fetch_season(s))
    else:
        {"fit": cmd_fit, "backtest": cmd_backtest, "forecast": cmd_forecast}[a.cmd](a)


if __name__ == "__main__":
    main()
