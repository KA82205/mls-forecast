"""MLS model command line.

  python run.py fetch current         refresh the season in progress (whatever ASA calls it)
  python run.py fetch 2013..2026      refresh a range of calendar-year seasons; "all" = every saved one
                                      (new and updated matches only; --full downloads every match again)
  python run.py check                 fail if matches that finished days ago are missing from the history
  python run.py names                 refresh club and head-coach names only
  python run.py fit                   fit parameters, holding out the four most recent seasons
  python run.py fit --train-end 2026  fit on every season up to and including that one
  python run.py backtest              scores, calibration and ablation on the held-out seasons
  python run.py refit-if-due          validate and refit once a season has been completed
  python run.py ext                   refresh schedule, results, standings and lineups
  python run.py site                  rebuild docs/data/forecast.json for the website
  python run.py watch                 minutes until the next refresh while matches are on (blank if none)

Seasons are named the way the data source names them ("2026", or "2027-28" for a
season that spans two years). Nothing here assumes a particular year.
"""
from __future__ import annotations

import argparse
import json
import shutil
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd
import requests

from mls import backtest as bt
from mls.data import load_all
from mls.fetch import DATA_DIR
from mls.ratings import FIT_KEYS, Params
from mls.seasons import expand, saved, validation_split

ROOT = Path(__file__).resolve().parent
PARAMS = ROOT / "config" / "params.json"
FIT_META = ROOT / "config" / "fit.json"
OUT = ROOT / "output"
HISTORY_FROM = 2013          # first season ASA covers


def load_params() -> Params:
    return Params(**json.loads(PARAMS.read_text())) if PARAMS.exists() else Params()


def cmd_fetch(args):
    from mls import fetch
    have = saved(DATA_DIR)
    today = date.today()
    try:
        fetch.fetch_teams()
        labels = []
        for tok in args.seasons:
            if tok == "current":
                if not have:   # first run: the whole history first
                    labels += [str(y) for y in range(HISTORY_FROM, today.year)]
                labels += fetch.current_seasons(today, have)
            else:
                labels += expand([tok], have, today)
        for s in dict.fromkeys(labels):
            print(f"fetching {s} ...", flush=True)
            if not fetch.update_season(s, full=args.full):
                print(f"  no games listed for {s}")
    except requests.RequestException as e:
        if not have:
            raise
        # the saved matches are still good: the forecast goes ahead with them (see cmd_check)
        print(f"::warning title=Match history::American Soccer Analysis did not answer ({type(e).__name__}). "
              "Carrying on with the saved matches; the next run tries again.")


def cmd_check(args):
    from mls import fetch
    if fetch.behind():
        print(f"::error title=Match history::Matches that finished more than {fetch.LATE_DAYS} days ago are still "
              "missing. American Soccer Analysis may be down, or may have changed something.")
        raise SystemExit(1)
    print("the match history is up to date")


def cmd_names(args):
    from mls import fetch
    fetch.fetch_teams()


def split(train_end: str | None):
    labels = saved(DATA_DIR)
    if train_end in (None, "", "auto"):
        train, test = validation_split(labels)
    else:
        if train_end == "latest":
            train_end = labels[-1]
        train = [s for s in labels if s <= train_end]
        test = [s for s in labels if s > train_end]
    return labels, train, test


def cmd_fit(args):
    labels, train, _ = split(args.train_end)
    m = load_all(labels)
    p = bt.fit(m, train, maxiter=args.maxiter)
    PARAMS.write_text(json.dumps(p.to_dict(), indent=2))
    # a fair test of the pressure index: refit with it switched off
    keys = [k for k in FIT_KEYS if k != "w_press"]
    p_np = bt.fit(m, train, p0=replace(p, w_press=0.0), keys=keys, maxiter=args.maxiter)
    (ROOT / "config" / "params_no_pressure.json").write_text(json.dumps(p_np.to_dict(), indent=2))
    FIT_META.write_text(json.dumps({"train": [train[0], train[-1]],
                                    "fitted": datetime.now(timezone.utc).strftime("%Y-%m-%d")}, indent=2) + "\n")
    print(f"fit on {train[0]}-{train[-1]}")
    print(json.dumps(p.to_dict(), indent=2))


def cmd_backtest(args):
    labels, train, test = split(args.train_end)
    m = load_all(labels)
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
    (OUT / "backtest.json").write_text(json.dumps({"train": [train[0], train[-1]], "test": [test[0], test[-1]],
                                                   "games": int(mask.sum())}, indent=2) + "\n")
    pd.set_option("display.width", 160)
    print(f"trained on {train[0]}-{train[-1]}, held-out seasons {test[0]}-{test[-1]}")
    print(pd.Series(summary).round(4).to_string())
    print("\ncalibration\n", cal.round(3).to_string(index=False))
    print("\nablation (lower log_loss / rps is better)\n",
          abl[["games", "log_loss", "brier", "rps", "pred_draw", "act_draw"]].round(4).to_string())


def due() -> bool:
    """A refit is due when a season newer than the last fit has been completed
    (a newer season has started after it), or when there are no parameters yet."""
    labels = saved(DATA_DIR)
    if not PARAMS.exists():
        return True
    if len(labels) < 2:
        return False
    done = labels[-2]
    last = json.loads(FIT_META.read_text())["train"][1] if FIT_META.exists() else None
    return last is None or done > last


def cmd_refit_if_due(args):
    if not (args.force or due()):
        print("parameters are up to date")
        return
    # 1. validate: fit without the most recent seasons, score on them, keep those numbers
    cmd_fit(argparse.Namespace(train_end="auto", maxiter=args.maxiter))
    cmd_backtest(argparse.Namespace(train_end="auto"))
    shutil.copy(PARAMS, ROOT / "config" / "params_validation.json")
    for name in ("calibration.csv", "ablation.csv"):
        shutil.copy(OUT / name, OUT / name.replace(".csv", "_validation.csv"))
    shutil.copy(OUT / "backtest.json", OUT / "backtest_validation.json")
    # 2. production: fit on everything
    cmd_fit(argparse.Namespace(train_end="latest", maxiter=args.maxiter))


def cmd_ext(args):
    from mls import ext
    ext.snapshot()


def cmd_site(args):
    from mls import site
    out = site.build(sims=args.sims)
    se = out["season"]
    print(f"site data: {out['updated']}, season {se['label']} ({se['phase']}), ratings through "
          f"{out['data_through']}, {len(out['matches'])} matches listed")
    for o in out.get("odds", [])[:8]:
        print(f"  {o['team']:5s} champion {o['champion']:.3f}")


def cmd_watch(args):
    from mls import ext
    wait = ext.watch_wait()
    print("" if wait is None else wait)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("seasons", nargs="+")
    f.add_argument("--full", action="store_true", help="download every match again, not only new and updated ones")
    sub.add_parser("check")
    sub.add_parser("names")
    ft = sub.add_parser("fit")
    ft.add_argument("--train-end", default="auto", help='"auto", "latest" or a season label')
    ft.add_argument("--maxiter", type=int, default=400)
    b = sub.add_parser("backtest")
    b.add_argument("--train-end", default="auto")
    r = sub.add_parser("refit-if-due")
    r.add_argument("--force", action="store_true")
    r.add_argument("--maxiter", type=int, default=400)
    sub.add_parser("ext")
    s = sub.add_parser("site")
    s.add_argument("--sims", type=int, default=20000)
    sub.add_parser("watch")
    a = ap.parse_args()
    {"fetch": cmd_fetch, "check": cmd_check, "names": cmd_names, "fit": cmd_fit, "backtest": cmd_backtest,
     "refit-if-due": cmd_refit_if_due, "ext": cmd_ext, "site": cmd_site, "watch": cmd_watch}[a.cmd.replace("_", "-")](a)


if __name__ == "__main__":
    main()
