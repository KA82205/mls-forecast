"""MLS model command line.

  python run.py fetch 2013-2026   download or refresh seasons of match history
  python run.py names             refresh club and head-coach names only
  python run.py fit               fit parameters on past seasons, write config/params.json
  python run.py backtest          scores, calibration and ablation on held-out seasons
  python run.py ext               refresh schedule, results, seeds and lineups
  python run.py site              rebuild docs/data/forecast.json for the website
"""
from __future__ import annotations

import argparse
import json
from dataclasses import replace
from pathlib import Path

import pandas as pd

from mls import backtest as bt
from mls.data import load_all
from mls.ratings import FIT_KEYS, Params

ROOT = Path(__file__).resolve().parent
PARAMS = ROOT / "config" / "params.json"
OUT = ROOT / "output"
FIRST, TRAIN_END, LAST = 2013, 2022, 2026


def load_params() -> Params:
    return Params(**json.loads(PARAMS.read_text())) if PARAMS.exists() else Params()


def seasons_range(a, b):
    return list(range(a, b + 1))


def cmd_fetch(args):
    from mls import fetch
    fetch.fetch_teams()
    seasons = []
    for tok in args.seasons:
        lo, _, hi = tok.partition("-")
        seasons += seasons_range(int(lo), int(hi or lo))
    for s in seasons:
        print(f"fetching {s} ...", flush=True)
        fetch.save_season(s, fetch.fetch_season(s))


def cmd_names(args):
    from mls import fetch
    fetch.fetch_teams()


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


def cmd_ext(args):
    from mls import ext
    ext.snapshot()


def cmd_site(args):
    from mls import site
    out = site.build(sims=args.sims)
    print(f"site data: {out['updated']}, ratings through {out['data_through']}, "
          f"{len(out['matches'])} matches listed")
    for o in out.get("odds", [])[:8]:
        if o["alive"]:
            print(f"  {o['team']:5s} final {o['Final']:.3f}  champion {o['Champion']:.3f}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("seasons", nargs="+")
    ft = sub.add_parser("fit")
    ft.add_argument("--train-end", type=int, default=TRAIN_END)
    ft.add_argument("--maxiter", type=int, default=400)
    b = sub.add_parser("backtest")
    b.add_argument("--train-end", type=int, default=TRAIN_END)
    sub.add_parser("names")
    sub.add_parser("ext")
    s = sub.add_parser("site")
    s.add_argument("--sims", type=int, default=20000)
    a = ap.parse_args()
    {"fetch": cmd_fetch, "names": cmd_names, "fit": cmd_fit, "backtest": cmd_backtest, "ext": cmd_ext, "site": cmd_site}[a.cmd](a)


if __name__ == "__main__":
    main()
