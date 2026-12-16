"""How uncertain should the season simulation be?

Ratings are estimates, and clubs change during a season, so the simulation gives
each club a random shift in strength (spread `sigma`) before playing out the rest
of a season. This picks sigma from history: for every complete past season, from
three points (after 10, 19 and 29 rounds), simulate the rest with the ratings the
model had then, and score each club's actual final position against the
simulated chances. The sigma with the best score is saved to config/epl/season.json.

Scores: the average log loss of each club's actual final position (with a floor,
so an "impossible" finish is not infinitely bad), and the Brier score of the
title, top-four and relegation calls.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from mls.league import rank, table_from_results

from .backtest import Context, league_cfg
from .paths import CONFIG
from .ratings import Params, walk
from .season import simulate

CHECKPOINTS = (10, 19, 29)
GRID = (0.0, 0.04, 0.07, 0.10, 0.13, 0.16, 0.20, 0.24, 0.28)


def season_cases(ctx: Context, p: Params, seasons, cfg) -> list[dict]:
    """For each season and checkpoint: the ratings then, the table then, what was left, how it ended."""
    m = ctx.m
    cases = []
    for s in seasons:
        g = m[(m["season"] == s) & m["played"]].sort_values("date")
        if len(g) < 370:
            continue
        ids = sorted(set(g["home_id"]) | set(g["away_id"]))
        res = list(zip(g["home_id"], g["away_id"], g["hg"].astype(int), g["ag"].astype(int)))
        final = table_from_results(res, ids, cfg)
        order = rank(final, ids, cfg["tiebreakers"])
        final_pos = {t: i for i, t in enumerate(order)}
        for cp in CHECKPOINTS:
            cut = g.iloc[cp * 10 - 1]["date"]          # about cp rounds in
            before = m[m["date"] <= cut]
            st, _, _ = walk(before, p, champ=ctx.champ, closed=ctx.closed)
            done = g[g["date"] <= cut]
            left = g[g["date"] > cut]
            table = table_from_results(list(zip(done["home_id"], done["away_id"], done["hg"].astype(int),
                                                done["ag"].astype(int))), ids, cfg)
            cases.append({"season": s, "cp": cp, "st": st, "ids": ids, "table": table,
                          "fixtures": list(zip(left["home_id"], left["away_id"])), "final": final_pos})
    return cases


def score(cases, p: Params, sigma: float, cfg, n: int = 4000) -> dict:
    ll, brier, k = 0.0, 0.0, 0
    for c in cases:
        st = c["st"]
        base = {t: {"pts": c["table"][t]["pts"], "w": c["table"][t]["w"], "gf": c["table"][t]["gf"],
                    "ga": c["table"][t]["ga"]} for t in c["ids"]}
        out = simulate(c["ids"], base, c["fixtures"], lambda h, a: st.lambdas(h, a, p), p.rho, cfg,
                       n=n, sigma=sigma, seed=7)
        for t in c["ids"]:
            pos = np.array(out[t]["pos"])
            fp = c["final"][t]
            ll -= np.log(max(pos[fp], 1e-3))
            for pl in cfg["places"]:
                y = 1.0 if pl["from"] - 1 <= fp <= pl["to"] - 1 else 0.0
                brier += (out[t][pl["key"]] - y) ** 2
            k += 1
    return {"sigma": sigma, "pos_log_loss": ll / k, "places_brier": brier / k, "clubs": k}


def run(p: Params, ctx: Context, seasons) -> dict:
    cfg = league_cfg()
    cases = season_cases(ctx, p, seasons, cfg)
    rows = [score(cases, p, s, cfg) for s in GRID]
    for r in rows:
        print(f"  sigma {r['sigma']:.2f}: position log loss {r['pos_log_loss']:.4f}, places Brier {r['places_brier']:.4f}")
    best = min(rows, key=lambda r: r["pos_log_loss"])
    out = {"sigma": best["sigma"], "seasons": [seasons[0], seasons[-1]], "checkpoints": list(CHECKPOINTS),
           "grid": rows, "fitted": datetime.now(timezone.utc).strftime("%Y-%m-%d")}
    (CONFIG / "season.json").write_text(json.dumps(out, indent=2) + "\n")
    return out
