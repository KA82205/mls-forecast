"""Where a forecast comes from.

A match forecast starts from two average sides on neutral ground and is built
from three parts of the model:

    home      the league-wide home edge (the host's expected goals go up)
    attack    the two attack ratings
    defence   the two defence ratings

Switching the parts on in a different order gives each a slightly different
effect, because probabilities do not add the way goals do. Each part's share
is therefore its Shapley value: its average effect over every order the parts
could be switched on in. The shares add up exactly to the forecast.
"""
from __future__ import annotations

from itertools import combinations

import numpy as np

from .dixon_coles import wdl
from .playoffs import best_of_three_from, match_advance

PARTS = ("home", "attack", "defence")
# Shapley weight for a part joining a group of size s, with three parts: s! (3 - s - 1)! / 3!
WEIGHT = {0: 1 / 3, 1: 1 / 6, 2: 1 / 3}


def shapley(value) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    """Baseline value(no parts) and each part's share; baseline + shares = value(all parts)."""
    cache = {}

    def v(group):
        key = frozenset(group)
        if key not in cache:
            cache[key] = np.asarray(value(key), dtype=float)
        return cache[key]

    shares = {}
    for part in PARTS:
        others = [q for q in PARTS if q != part]
        total = 0.0
        for size in range(len(others) + 1):
            for group in combinations(others, size):
                total = total + WEIGHT[size] * (v({*group, part}) - v(group))
        shares[part] = total
    return v(()), shares


def breakdown(st, p, home: str, away: str, knockout: bool = False, extra_time: bool = True,
              series: dict | None = None) -> dict:
    """Split one match's forecast into its parts.

    League match: shares of [home win, draw, away win].
    Knockout match: shares of [home side goes through, away side goes through].
    series: {"first": team hosting games one and three, "wins": (first's wins, other's wins)}
    for a best of three; the shares are then of winning the series.
    """
    mu = st.mu
    h = p.home if st.home is None else st.home
    a = {home: st.a.get(home, 0.0), away: st.a.get(away, 0.0)}
    d = {home: st.d.get(home, 0.0), away: st.d.get(away, 0.0)}

    def lambdas(group, host, visitor):
        lh = mu + (h if "home" in group else 0.0)
        la = mu
        if "attack" in group:
            lh, la = lh + a[host], la + a[visitor]
        if "defence" in group:
            lh, la = lh - d[visitor], la - d[host]
        return float(np.exp(lh)), float(np.exp(la))

    def game(group, host, visitor):
        lh, la = lambdas(group, host, visitor)
        return match_advance(lh, la, p.rho, extra_time=extra_time)

    if series:
        first = series["first"]
        other = away if first == home else home
        wins = tuple(series["wins"])

        def value(group):
            pf = best_of_three_from(game(group, first, other), 1 - game(group, other, first), wins)
            ph = pf if first == home else 1 - pf
            return [ph, 1 - ph]
    elif knockout:
        def value(group):
            ph = game(group, home, away)
            return [ph, 1 - ph]
    else:
        def value(group):
            return list(wdl(*lambdas(group, home, away), p.rho))

    base, shares = shapley(value)
    r = lambda x, n=4: round(float(x), n)
    out = {
        "base": [r(x) for x in base],
        "parts": {k: [r(x) for x in shares[k]] for k in PARTS},
        "avg": r(np.exp(mu), 3),                                     # goals a side, average v average
        "home_x": r(np.exp(h), 3),                                   # the host's goals multiplier
        "attack": [r(np.exp(mu + a[home]), 3), r(np.exp(mu + a[away]), 3)],   # v an average defence
        "defence": [r(np.exp(mu - d[home]), 3), r(np.exp(mu - d[away]), 3)],  # allowed v an average attack
    }
    if series:
        out["series"] = {"first": "home" if series["first"] == home else "away",
                         "wins": [int(x) for x in (series["wins"] if series["first"] == home
                                                   else series["wins"][::-1])]}
    return out
