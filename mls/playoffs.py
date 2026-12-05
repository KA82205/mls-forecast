"""MLS Cup Playoffs: who advances.

A playoff match cannot end level, but the 90-minute model still predicts a
draw some share of the time. What happens to that draw depends on the round:

  Wild Card            90 minutes, then straight to penalties
  Round One (best of 3) each game: 90 minutes, then straight to penalties;
                       higher seed hosts games 1 and 3, lower seed hosts game 2
  Conference semis,    90 minutes, then 2 x 15 minutes of extra time,
  finals, MLS Cup      then penalties; higher seed hosts

Fixed bracket per conference: 1 v (8/9 winner) and 4 v 5 meet in one semi,
2 v 7 and 3 v 6 in the other.
"""
from __future__ import annotations

from dataclasses import dataclass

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


def best_of_three(st: State, p: Params, higher: str, lower: str, wins=(0, 0)) -> float:
    """Probability the higher seed wins a home-away-home best-of-3.

    `wins` is the current series score (higher, lower) so a series already
    under way can be priced from where it stands.
    """
    lh, la = st.lambdas(higher, lower, p)
    g_home = match_advance(lh, la, p.rho, extra_time=False)          # higher seed at home
    lh2, la2 = st.lambdas(lower, higher, p)
    g_away = 1 - match_advance(lh2, la2, p.rho, extra_time=False)    # higher seed away
    games = [g_home, g_away, g_home]

    def rec(i, hw, lw):
        if hw == 2:
            return 1.0
        if lw == 2:
            return 0.0
        q = games[i]
        return q * rec(i + 1, hw + 1, lw) + (1 - q) * rec(i + 1, hw, lw + 1)

    return rec(wins[0] + wins[1], *wins)


def single_match(st: State, p: Params, host: str, visitor: str, extra_time: bool) -> float:
    lh, la = st.lambdas(host, visitor, p)
    return match_advance(lh, la, p.rho, extra_time)


@dataclass
class Bracket:
    """Seeds 1..9 for each conference, by team id, plus regular-season points
    (for MLS Cup hosting) and any results already decided."""
    east: list[str]
    west: list[str]
    points: dict[str, float]
    decided: dict[str, str] | None = None       # match key -> winner id
    series: dict[str, tuple[int, int]] | None = None  # round-one key -> (higher, lower) wins


def _conf_path(conf: str, seeds: list[str], odds, rng, decided, series, seed_of):
    """Simulate one conference once; returns the champion and every team's furthest round."""
    reached = {t: "R1" for t in seeds[:7]}
    reached[seeds[7]] = reached[seeds[8]] = "Playoffs"

    def play(key, first, second, kind, wins=(0, 0)):
        if key in decided:
            return decided[key]
        return first if rng.random() < odds(kind, first, second, wins) else second

    s = seeds
    wc = play(f"{conf}-WC", s[7], s[8], "pens")
    reached[wc] = "R1"
    r1 = []
    for hi, lo in ((s[0], wc), (s[3], s[4]), (s[1], s[6]), (s[2], s[5])):
        key = f"{conf}-R1-{seed_of[hi]}v{seed_of[lo]}"
        w = play(key, hi, lo, "series", (series or {}).get(key, (0, 0)))
        reached[w] = "SF"
        r1.append(w)
    semis = []
    for a, b in ((r1[0], r1[1]), (r1[2], r1[3])):
        host, vis = (a, b) if seed_of[a] < seed_of[b] else (b, a)
        w = play(f"{conf}-SF-{seed_of[host]}v{seed_of[vis]}", host, vis, "extra")
        reached[w] = "CF"
        semis.append(w)
    a, b = semis
    host, vis = (a, b) if seed_of[a] < seed_of[b] else (b, a)
    champ = play(f"{conf}-CF", host, vis, "extra")
    reached[champ] = "Final"
    return champ, reached


ROUNDS = ["Playoffs", "R1", "SF", "CF", "Final", "Champion"]


def simulate_playoffs(st: State, p: Params, br: Bracket, n: int = 20000, seed: int = 7):
    """Monte Carlo the bracket. Returns {team: {round: probability of reaching it}}."""
    rng = np.random.default_rng(seed)
    decided = br.decided or {}
    seed_of = {t: i + 1 for i, t in enumerate(br.east)} | {t: i + 1 for i, t in enumerate(br.west)}
    teams = br.east + br.west
    counts = {t: dict.fromkeys(ROUNDS, 0) for t in teams}
    memo: dict = {}

    def odds(kind, first, second, wins=(0, 0)):
        """Chance `first` (the host or higher seed) advances; each matchup is priced once."""
        k = (kind, first, second, wins)
        if k not in memo:
            memo[k] = (best_of_three(st, p, first, second, wins) if kind == "series"
                       else single_match(st, p, first, second, extra_time=kind == "extra"))
        return memo[k]

    for _ in range(n):
        e, re = _conf_path("E", br.east, odds, rng, decided, br.series, seed_of)
        w, rw = _conf_path("W", br.west, odds, rng, decided, br.series, seed_of)
        host, vis = (e, w) if br.points.get(e, 0) >= br.points.get(w, 0) else (w, e)
        champ = decided.get("MLS-Cup") or (host if rng.random() < odds("extra", host, vis) else vis)
        for reached in (re, rw):
            for t, rd in reached.items():
                for r in ROUNDS[: ROUNDS.index(rd) + 1]:
                    counts[t][r] += 1
        counts[champ]["Champion"] += 1
    return {t: {r: c / n for r, c in rc.items()} for t, rc in counts.items()}
