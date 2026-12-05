"""Knockout games: who advances.

A playoff game cannot end level, but the 90-minute model still predicts a
draw some share of the time. What happens to that draw depends on the round's
rule (config/league.json): either straight to penalties, or 2 x 15 minutes of
extra time and then penalties. A best-of-three series is three such games,
the higher seed hosting the first and third.
"""
from __future__ import annotations

import numpy as np
from scipy.stats import poisson

from .dixon_coles import wdl
from .ratings import Params, State

SHOOTOUT_HOME = 0.5      # shootouts are close to a coin flip historically
ET_SHARE = 30 / 90       # extra time is a third of a match ...
ET_FATIGUE = 0.85        # ... played by tired legs, so fewer goals per minute


def extra_time_wdl(lam_h: float, lam_a: float) -> tuple[float, float, float]:
    lh, la = lam_h * ET_SHARE * ET_FATIGUE, lam_a * ET_SHARE * ET_FATIGUE
    g = np.arange(8)
    p = np.outer(poisson.pmf(g, lh), poisson.pmf(g, la))
    p /= p.sum()
    return float(np.tril(p, -1).sum()), float(np.trace(p)), float(np.triu(p, 1).sum())


def match_advance(lam_h: float, lam_a: float, rho: float, extra_time: bool,
                  shootout_home: float = SHOOTOUT_HOME) -> float:
    """Probability the HOME side wins a knockout match (any route)."""
    w, d, _ = wdl(lam_h, lam_a, rho)
    if not extra_time:
        return w + d * shootout_home
    ew, ed, _ = extra_time_wdl(lam_h, lam_a)
    return w + d * (ew + ed * shootout_home)


def best_of_three_from(home, away, wins=(0, 0)):
    """Chance the higher seed takes a best-of-three from `wins` (higher, lower).

    home: its chance of winning a game it hosts (games one and three);
    away: its chance of winning game two. Works on numbers or numpy arrays.
    """
    games = [home, away, home]

    def rec(i, hw, lw):
        if hw == 2:
            return 1.0
        if lw == 2:
            return 0.0
        q = games[i]
        return q * rec(i + 1, hw + 1, lw) + (1 - q) * rec(i + 1, hw, lw + 1)

    return rec(wins[0] + wins[1], *wins)


def best_of_three(st: State, p: Params, higher: str, lower: str, wins=(0, 0),
                  extra_time: bool = False) -> float:
    """Probability the higher seed wins a home-away-home best of three, from the
    current series score `wins` (higher, lower)."""
    lh, la = st.lambdas(higher, lower, p)
    lh2, la2 = st.lambdas(lower, higher, p)
    return best_of_three_from(match_advance(lh, la, p.rho, extra_time),
                              1 - match_advance(lh2, la2, p.rho, extra_time), wins)


def single_match(st: State, p: Params, host: str, visitor: str, extra_time: bool) -> float:
    lh, la = st.lambdas(host, visitor, p)
    return match_advance(lh, la, p.rho, extra_time)
