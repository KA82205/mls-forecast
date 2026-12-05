"""Season simulator: play out the remaining regular season, seed the playoffs,
then run the bracket. Gives playoff odds, seed odds, Supporters' Shield odds
and MLS Cup odds for every team.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from .dixon_coles import score_matrix
from .playoffs import Bracket, simulate_playoffs, ROUNDS
from .ratings import Params, State

CONFIG = Path(__file__).resolve().parent.parent / "config" / "conferences.json"


def conferences(season: int, names: dict[str, str]) -> dict[str, str]:
    """team_id -> 'East' / 'West' using name fragments from the config file."""
    cfg = json.loads(CONFIG.read_text())[str(season)]
    out = {}
    for tid, name in names.items():
        for conf, frags in ((c, f) for c, f in cfg.items()):
            if any(fr.lower() in str(name).lower() for fr in frags):
                out[tid] = conf
    return out


def standings(games: pd.DataFrame) -> pd.DataFrame:
    """Points table from played games (columns home_id, away_id, hg, ag)."""
    rows = []
    for r in games.itertuples(index=False):
        rows.append((r.home_id, r.hg, r.ag))
        rows.append((r.away_id, r.ag, r.hg))
    t = pd.DataFrame(rows, columns=["team", "gf", "ga"])
    t["w"] = (t.gf > t.ga).astype(int)
    t["d"] = (t.gf == t.ga).astype(int)
    t["pts"] = 3 * t.w + t.d
    agg = t.groupby("team")[["pts", "w", "d", "gf", "ga"]].sum()
    agg["gd"] = agg.gf - agg.ga
    return agg


def simulate_season(season_games: pd.DataFrame, st: State, p: Params, conf_of: dict[str, str],
                    n: int = 10000, seed: int = 11, playoff_sims: int = 1,
                    spots: int = 9) -> pd.DataFrame:
    """Monte Carlo the rest of a regular season and the playoffs that follow.

    Ratings are held fixed at their current values (no in-simulation updating),
    which slightly understates spread late in the season; the rating
    uncertainty is a later refinement.
    """
    rng = np.random.default_rng(seed)
    reg = season_games[~season_games["knockout"]]
    done = reg[reg["played"]]
    left = reg[~reg["played"]]
    base = standings(done)
    teams = sorted(set(reg.home_id) | set(reg.away_id))
    base = base.reindex(teams, fill_value=0)

    # pre-compute every remaining fixture's score distribution once
    fixtures = []
    for r in left.itertuples(index=False):
        lh, la = st.lambdas(r.home_id, r.away_id, p)
        P = score_matrix(lh, la, p.rho)
        fixtures.append((r.home_id, r.away_id, P.ravel().cumsum(), P.shape[1]))

    idx = {t: i for i, t in enumerate(teams)}
    tally = {t: {"playoffs": 0, "shield": 0, "seed_sum": 0.0, "pts_sum": 0.0} | {r: 0 for r in ROUNDS}
             for t in teams}
    seed_counts = {t: np.zeros(spots + 1) for t in teams}

    for _ in range(n):
        pts = base["pts"].to_numpy(float).copy()
        w = base["w"].to_numpy(float).copy()
        gd = base["gd"].to_numpy(float).copy()
        gf = base["gf"].to_numpy(float).copy()
        for h, a, cdf, width in fixtures:
            k = int(np.searchsorted(cdf, rng.random() * cdf[-1]))
            hg, ag = divmod(k, width)
            i, j = idx[h], idx[a]
            gf[i] += hg; gf[j] += ag; gd[i] += hg - ag; gd[j] += ag - hg
            if hg > ag:
                pts[i] += 3; w[i] += 1
            elif hg < ag:
                pts[j] += 3; w[j] += 1
            else:
                pts[i] += 1; pts[j] += 1
        # tiebreakers: points, wins, goal difference, goals for, then random
        key = np.lexsort((rng.random(len(teams)), -gf, -gd, -w, -pts))
        order = [teams[k] for k in key]
        tally[order[0]]["shield"] += 1
        seeds = {"East": [], "West": []}
        for t in order:
            c = conf_of.get(t)
            if c in seeds and len(seeds[c]) < spots:
                seeds[c].append(t)
        for t in teams:
            tally[t]["pts_sum"] += pts[idx[t]]
        for c, lst in seeds.items():
            for s_i, t in enumerate(lst, 1):
                tally[t]["playoffs"] += 1
                seed_counts[t][s_i] += 1
        if len(seeds["East"]) == spots and len(seeds["West"]) == spots:
            po = simulate_playoffs(st, p, Bracket(seeds["East"], seeds["West"],
                                   {t: pts[idx[t]] for t in teams}), n=playoff_sims,
                                   seed=int(rng.integers(1 << 31)))
            for t, rr in po.items():
                for r, v in rr.items():
                    tally[t][r] += v

    out = pd.DataFrame(tally).T / n
    out = out.rename(columns={"pts_sum": "proj_points"})
    out["conference"] = [conf_of.get(t, "?") for t in out.index]
    for s_i in range(1, spots + 1):
        out[f"seed_{s_i}"] = [seed_counts[t][s_i] / n for t in out.index]
    return out.drop(columns=["seed_sum"]).sort_values("Champion", ascending=False)
