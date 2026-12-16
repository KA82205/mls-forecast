"""Premier League model command line.

  python -m epl fetch current        refresh the season in progress (the whole history on a first run)
  python -m epl fetch all            download every season from 2000-01
  python -m epl espn current         shot-by-shot data from ESPN for the season in progress (and any
                                     earlier season from 2010-11 not finished downloading)
  python -m epl fit                  fit parameters, holding out the four most recent seasons
  python -m epl fit --train-end latest   fit on every season
  python -m epl backtest             scores, calibration, ablation and the market benchmark on held-out seasons
  python -m epl refit-if-due         validate and refit once a season has been completed (expected-goals
                                     model, ratings, and the spread of the season simulation)
  python -m epl calibrate            set the season simulation's spread from past seasons
  python -m epl ext                  refresh schedule, results, table, lineups and market names
  python -m epl site                 rebuild docs/premier-league/data/ for the website
  python -m epl watch                minutes until the next refresh while matches are on (blank if none)
  python -m epl probe                record what the outside feeds carry (data/epl/probe.json)
"""
from __future__ import annotations

import argparse
import json
import shutil
from dataclasses import replace
from datetime import datetime, timezone

import pandas as pd


def split(labels, train_end):
    from mls.seasons import validation_split
    if train_end in (None, "", "auto"):
        return validation_split(labels)
    if train_end == "latest":
        train_end = labels[-1]
    return [s for s in labels if s <= train_end], [s for s in labels if s > train_end]


def cmd_fit(a):
    from . import xg as XG
    from .backtest import Context, fit
    from .data import load_all
    from .paths import CONFIG
    from .ratings import Params
    m = load_all()
    ctx = Context(m, XG.load_model(getattr(a, "xg", "xg.json")))
    train, _ = split(ctx.labels, a.train_end)
    path = CONFIG / "params.json"
    p0 = Params(**json.loads(path.read_text())) if path.exists() else Params()
    p = fit(ctx, train, p0=p0, maxiter=a.maxiter)
    CONFIG.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(p.to_dict(), indent=2) + "\n")
    # the last complete season in the fit: a refit is due once a newer one is complete
    full = [s for s in train if (m["season"] == s).sum() >= 380 and m.loc[m["season"] == s, "played"].all()]
    (CONFIG / "fit.json").write_text(json.dumps({"train": [train[0], train[-1]], "complete": full[-1] if full else None,
                                                 "fitted": datetime.now(timezone.utc).strftime("%Y-%m-%d")}, indent=2) + "\n")
    print(f"fit on {train[0]} to {train[-1]}")
    print(json.dumps(p.to_dict(), indent=2))


def cmd_backtest(a):
    from . import xg as XG
    from .backtest import Context, ablation, calibration, metrics
    from .data import load_all
    from .paths import CONFIG, OUT
    from .ratings import Params
    m = load_all()
    ctx = Context(m, XG.load_model(getattr(a, "xg", "xg_validation.json")))
    train, test = split(ctx.labels, a.train_end)
    p = Params(**json.loads((CONFIG / getattr(a, "params", "params.json")).read_text()))
    OUT.mkdir(parents=True, exist_ok=True)
    P = ctx.predict(p)
    k = ctx.mask(test)
    summary = metrics(P[k], ctx.Y[k])
    cal = calibration(P[k], ctx.Y[k])
    abl = ablation(ctx, p, test)
    mk, km = ctx.market(test)
    same = metrics(P[km], ctx.Y[km])
    bench = {"games": int(km.sum()), "model": {x: round(float(same[x]), 4) for x in ("log_loss", "brier", "rps")},
             "market": {x: round(float(mk[x]), 4) for x in ("log_loss", "brier", "rps")},
             "source": "Bookmakers' closing odds (football-data.co.uk), overround removed",
             "seasons": [test[0], test[-1]]}
    cal.to_csv(OUT / "calibration.csv", index=False)
    abl.to_csv(OUT / "ablation.csv")
    (OUT / "backtest.json").write_text(json.dumps({"train": [train[0], train[-1]], "test": [test[0], test[-1]],
                                                   "games": int(k.sum())}, indent=2) + "\n")
    (OUT / "benchmark.json").write_text(json.dumps(bench, indent=2) + "\n")
    pd.set_option("display.width", 160)
    print(f"trained on {train[0]} to {train[-1]}, held-out seasons {test[0]} to {test[-1]}")
    print(pd.Series(summary).round(4).to_string())
    print("\nagainst the bookmakers' closing odds:", json.dumps(bench))
    print("\ncalibration\n", cal.round(3).to_string(index=False))
    print("\nablation (lower is better)\n", abl[["games", "log_loss", "brier", "rps", "pred_draw", "act_draw"]].round(4).to_string())


def due() -> bool:
    from . import fetch as F
    from .paths import CONFIG
    labels = F.saved("E0")
    if not (CONFIG / "params.json").exists():
        return True
    if len(labels) < 2:
        return False
    meta = json.loads((CONFIG / "fit.json").read_text()) if (CONFIG / "fit.json").exists() else {}
    last = meta.get("complete") or (meta.get("train") or [None, None])[1]
    return last is None or labels[-2] > last


def cmd_calibrate(a):
    from . import calibrate, xg as XG
    from .backtest import Context
    from .data import load_all
    from .paths import CONFIG
    from .ratings import Params
    m = load_all()
    ctx = Context(m, XG.load_model("xg.json"))
    p = Params(**json.loads((CONFIG / "params.json").read_text()))
    done = [s for s in ctx.labels if (m["season"] == s).sum() >= 380 and m.loc[m["season"] == s, "played"].all()]
    out = calibrate.run(p, ctx, done[-a.seasons:])
    print(f"season simulation spread: sigma = {out['sigma']}")


def cmd_refit_if_due(a):
    from . import fetch as F, xg as XG
    from .paths import CONFIG, OUT
    if not (a.force or due()):
        print("parameters are up to date")
        return
    train, _ = split(F.saved("E0"), "auto")
    # 1. validate: the expected-goals model and the ratings fit without the most recent
    #    seasons, scored on them; those numbers are kept for the site
    XG.refit(train[-1], name="xg_validation.json")
    cmd_fit(argparse.Namespace(train_end="auto", maxiter=a.maxiter, xg="xg_validation.json"))
    cmd_backtest(argparse.Namespace(train_end="auto", xg="xg_validation.json"))
    shutil.copy(CONFIG / "params.json", CONFIG / "params_validation.json")
    for name in ("calibration.csv", "ablation.csv", "backtest.json", "benchmark.json"):
        stem, ext = name.rsplit(".", 1)
        shutil.copy(OUT / name, OUT / f"{stem}_validation.{ext}")
    # 2. production: everything, then how uncertain the season simulation should be
    XG.refit(None, name="xg.json")
    cmd_fit(argparse.Namespace(train_end="latest", maxiter=a.maxiter, xg="xg.json"))
    cmd_calibrate(argparse.Namespace(seasons=12))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("seasons", nargs="+")
    e = sub.add_parser("espn")
    e.add_argument("seasons", nargs="+")
    e.add_argument("--minutes", type=float, default=95.0)
    ft = sub.add_parser("fit")
    ft.add_argument("--train-end", default="auto")
    ft.add_argument("--maxiter", type=int, default=2000)
    b = sub.add_parser("backtest")
    b.add_argument("--train-end", default="auto")
    b.add_argument("--params", default="params.json", help="parameter file in config/epl/")
    r = sub.add_parser("refit-if-due")
    r.add_argument("--force", action="store_true")
    r.add_argument("--maxiter", type=int, default=2000)
    c = sub.add_parser("calibrate")
    c.add_argument("--seasons", type=int, default=12)
    sub.add_parser("ext")
    s = sub.add_parser("site")
    s.add_argument("--sims", type=int, default=20000)
    sub.add_parser("watch")
    sub.add_parser("probe")
    a = ap.parse_args()
    if a.cmd == "fetch":
        from . import fetch
        fetch.fetch(a.seasons)
    elif a.cmd == "espn":
        from . import espn
        espn.update(a.seasons, minutes=a.minutes)
    elif a.cmd == "fit":
        cmd_fit(a)
    elif a.cmd == "backtest":
        cmd_backtest(a)
    elif a.cmd == "refit-if-due":
        cmd_refit_if_due(a)
    elif a.cmd == "calibrate":
        cmd_calibrate(a)
    elif a.cmd == "ext":
        from . import ext
        ext.snapshot()
    elif a.cmd == "site":
        from . import site
        out = site.build(sims=a.sims)
        se = out["season"]
        print(f"site data: {out['updated']}, season {se['label']} ({se['phase']}), ratings through "
              f"{out['data_through']}, {len(out['matches'])} matches listed")
        for o in out.get("odds", [])[:6]:
            print(f"  {o['team']:4s} {o['proj_pts']:5.1f} pts  title {o.get('champion', 0):.3f}  top4 {o.get('top4', 0):.3f}")
    elif a.cmd == "watch":
        from . import ext
        w = ext.watch_wait()
        print("" if w is None else w)
    elif a.cmd == "probe":
        from . import probe
        probe.main()


if __name__ == "__main__":
    main()
