"""Where a forecast comes from.

The model's expected goals for a match can be rewritten with three parts on
top of the league's scoring level mu:

    log lam_home = mu + h + s + G
    log lam_away = mu     + s - G

    h   the home edge, the same for every home side
    G   the balance between the two sides: half the gap between their attack
        ratings plus half the gap between their defence ratings
    s   the scoring level of the match-up: how far the two attacks together sit
        above the two defences together; it raises or lowers both sides'
        goals by the same factor

A forecast is built up in that order, every step a real state of the model:
two average sides on neutral ground, then the home edge, then the balance
between the sides, then the scoring level. So:

  * the home edge is worth the same in every match of a kind;
  * the balance is split between attack and defence in proportion to their two
    gaps, because the model treats a unit of either gap in exactly the same way;
  * the scoring level comes last: more goals mean fewer level games, so the
    side already ahead gets more out of its edge; fewer goals pull the chances
    together.

The parts add up exactly to the forecast.
"""
from __future__ import annotations

import numpy as np

from .dixon_coles import wdl
from .playoffs import best_of_three_from, match_advance

PARTS = ("home", "attack", "defence", "scoring")


def breakdown(st, p, home: str, away: str, knockout: bool = False, extra_time: bool = True,
              series: dict | None = None) -> dict:
    """Split one match's forecast into its parts.

    League match: changes to [home win, draw, away win].
    Knockout match: changes to [home side goes through, away side goes through].
    series: {"first": team hosting games one and three, "wins": (first's wins, other's wins)}
    for a best of three; the parts are then changes to the chance of winning the series.
    """
    mu = st.mu
    h = p.home if st.home is None else st.home
    a_h, a_a = st.a.get(home, 0.0), st.a.get(away, 0.0)
    d_h, d_a = st.d.get(home, 0.0), st.d.get(away, 0.0)
    g_att, g_def = (a_h - a_a) / 2, (d_h - d_a) / 2         # toward the home side
    bal = g_att + g_def
    level = (a_h + a_a) / 2 - (d_h + d_a) / 2

    def goals(edge, lv, b, host_is_home=True):
        b = b if host_is_home else -b
        return float(np.exp(mu + (h if edge else 0.0) + lv + b)), float(np.exp(mu + lv - b))

    def host_wins(edge, lv, b, host_is_home):
        return match_advance(*goals(edge, lv, b, host_is_home), p.rho, extra_time=extra_time)

    if series:
        first_is_home = series["first"] == home
        wins = tuple(series["wins"])

        def value(edge, lv, b):
            one = host_wins(edge, lv, b, first_is_home)               # games one and three
            two = 1 - host_wins(edge, lv, b, not first_is_home)       # game two, away
            pf = best_of_three_from(one, two, wins)
            ph = pf if first_is_home else 1 - pf
            return np.array([ph, 1 - ph])
    elif knockout:
        def value(edge, lv, b):
            ph = host_wins(edge, lv, b, True)
            return np.array([ph, 1 - ph])
    else:
        def value(edge, lv, b):
            return np.array(wdl(*goals(edge, lv, b), p.rho))

    base = value(False, 0.0, 0.0)
    with_home = value(True, 0.0, 0.0)
    balanced = value(True, 0.0, bal)
    final = value(True, level, bal)
    strength = balanced - with_home
    if abs(bal) > 1e-6:
        attack = strength * (g_att / bal)
    else:                                   # the two gaps cancel out: split by the slope at no gap
        eps = 1e-4
        attack = (value(True, 0.0, eps) - value(True, 0.0, -eps)) / (2 * eps) * g_att
    parts = {"home": with_home - base, "attack": attack, "defence": strength - attack,
             "scoring": final - balanced}

    r = lambda x, n=4: round(float(x), n)
    out = {
        "base": [r(x) for x in base],
        "parts": {k: [r(x) for x in parts[k]] for k in PARTS},
        "avg": r(np.exp(mu), 3),                                                # goals a side, average v average
        "home_x": r(np.exp(h), 3),                                              # the host's goals multiplier
        "attack": [r(np.exp(mu + a_h), 3), r(np.exp(mu + a_a), 3)],             # v an average defence
        "defence": [r(np.exp(mu - d_h), 3), r(np.exp(mu - d_a), 3)],            # allowed v an average attack
        "level_x": r(np.exp(level), 3),                                         # both sides' goals multiplier
        "goals": r(sum(goals(True, level, bal)), 2),                            # expected goals in this match
    }
    if series:
        out["series"] = {"first": "home" if series["first"] == home else "away",
                         "wins": [int(x) for x in (series["wins"] if series["first"] == home
                                                   else series["wins"][::-1])]}
    return out
