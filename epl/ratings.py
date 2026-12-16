"""Premier League team ratings.

Each club has an attack rating a and a defence rating d on the log-goals scale.
Before a match the model expects

    lam_home = exp(mu + home + a[home] - d[away])
    lam_away = exp(mu        + a[away] - d[home])

After it, each side gets a performance score in goal units and both ratings move
toward it in proportion to the miss (a stochastic-gradient step on a Poisson
likelihood, as in the MLS model):

    a[team]     += k * w * (perf - lam)
    d[opponent] -= k * w * (perf - lam)

Performance blends a measure of the chances a side created with real goals.
From 2013-14 on the measure is our own expected goals (epl/xg.py, built from
ESPN's shot-by-shot commentary), with attempts taken while the score was level
counted fully and the rest at `beta` (trailing sides pile on weak shots, leading
sides sit back):

    xg'    = xG level + beta * (xG - xG level)
    perf   = (1 - w_goals) * xg' * scale_xg + w_goals * goals

For older matches (and the odd match whose commentary misses a goal) it is a
shot count:

    shots  = on target + r_off * off target + r_corner * corners
    perf   = (1 - w_goals_old) * shots * scale + w_goals_old * goals

Each `scale` turns its measure into goals: goals per unit of it across recent
matches (a running ratio, so a change in how shots are counted, or a drift in
the xG model's level, is absorbed). Every weight is fit to past seasons.

A match with a red card counts for less (w = red_w): a side down to ten men
plays a different game. Early in a season ratings move faster (k_early), since
summer transfers make them least certain then: the step is
k * (1 + k_early * exp(-games / 10)) for a club's games so far that season. Between seasons ratings are pulled toward the average
(carry), and a promoted club starts from where promoted clubs usually start,
moved by how strong it was in the Championship (goal difference per game).
With no crowds (most of 2020-21) the home edge shrinks to a share `nofans`.

The home edge drifts with results at `home_rate`. That rate is set rather than
fit: the fit could not tell a slow drift from one with about two seasons of
memory (training loss within 0.0001), and the home edge has been shrinking
since 2020, so it follows the last two seasons or so.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd

X0 = 0.7          # a typical promoted club's Championship goal difference per game
SCALE_MEMORY = 300  # matches: the shot-to-goal ratio looks back most of a season
EARLY_GAMES = 10.0  # how quickly the early-season boost fades


@dataclass
class Params:
    mu: float = 0.30
    home: float = 0.25
    k: float = 0.035
    k_early: float = 0.0
    carry: float = 0.75
    prom_pen: float = 0.25
    prom_slope: float = 0.12
    w_goals: float = 0.35
    w_goals_old: float = 0.6
    beta: float = 0.6
    r_off: float = 0.25
    r_corner: float = 0.10
    red_w: float = 0.6
    nofans: float = 0.2
    rho: float = -0.05
    mu_rate: float = 0.002
    home_rate: float = 0.0015  # set, not fit: about two seasons of memory (see below)
    use_xg: bool = True        # False: shot counts everywhere (for the comparison in the back-test)

    def to_dict(self):
        return asdict(self)


FIT_KEYS = ["home", "k", "k_early", "carry", "prom_pen", "prom_slope", "w_goals", "w_goals_old",
            "beta", "r_off", "r_corner", "red_w", "nofans", "rho"]
BOUNDS = {"home": (0.0, 0.6), "home_rate": (0.0, 0.01), "k": (0.005, 0.15), "k_early": (0.0, 3.0), "carry": (0.2, 1.0),
          "prom_pen": (0.0, 0.6), "prom_slope": (0.0, 0.5), "w_goals": (0.0, 1.0), "w_goals_old": (0.0, 1.0),
          "beta": (0.0, 1.0), "r_off": (0.0, 1.0),
          "r_corner": (0.0, 0.6), "red_w": (0.0, 1.0), "nofans": (0.0, 1.0), "rho": (-0.25, 0.1),
          "mu_rate": (0.0, 0.01)}


@dataclass
class State:
    a: dict = field(default_factory=dict)
    d: dict = field(default_factory=dict)
    mu: float = 0.30
    home: float = 0.25
    season: str | None = None
    teams: set = field(default_factory=set)       # clubs in the season under way
    games: dict = field(default_factory=dict)     # each club's games so far this season
    goals: float = 0.0                            # running totals for the shot-to-goal scale
    shots: float = 0.0
    xgoals: float = 0.0                           # ... and for the expected-goals scale
    xg: float = 0.0

    def lambdas(self, h: str, a: str, p: Params, crowd: bool = True, neutral: bool = False):
        edge = 0.0 if neutral else self.home * (1.0 if crowd else p.nofans)
        lh = np.exp(self.mu + edge + self.a.get(h, 0.0) - self.d.get(a, 0.0))
        la = np.exp(self.mu + self.a.get(a, 0.0) - self.d.get(h, 0.0))
        return float(lh), float(la)

    @property
    def scale(self) -> float | None:
        return self.goals / self.shots if self.shots > 50 else None

    @property
    def scale_xg(self) -> float | None:
        return self.xgoals / self.xg if self.xg > 50 else None

    def new_season(self, season: str, teams, p: Params, champ: dict | None = None):
        """Pull last season's ratings toward the average and seat the promoted clubs."""
        prev = self.teams
        for t in list(self.a):
            self.a[t] *= p.carry
            self.d[t] *= p.carry
        for t in teams:
            if prev and t not in prev:                    # promoted (or back after a while)
                x = (champ or {}).get(t, X0)
                s = -p.prom_pen + p.prom_slope * (x - X0)
                self.a[t] = s
                self.d[t] = s
            else:
                self.a.setdefault(t, 0.0)
                self.d.setdefault(t, 0.0)
        ca = np.mean([self.a[t] for t in teams])
        cd = np.mean([self.d[t] for t in teams])
        for t in self.a:
            self.a[t] -= ca
            self.d[t] -= cd
        self.season = season
        self.teams = set(teams)
        self.games = {t: 0 for t in teams}


def shot_measure(shots, sot, corners, p: Params):
    """On target + r_off * off target + r_corner * corners; None when shots are missing."""
    if shots is None or sot is None or np.isnan(shots) or np.isnan(sot):
        return None
    c = 0.0 if corners is None or np.isnan(corners) else corners
    return sot + p.r_off * max(shots - sot, 0.0) + p.r_corner * c


def crowds(dates: pd.Series, closed: list[list[str]]) -> np.ndarray:
    """True where the match was played with a crowd."""
    ok = np.ones(len(dates), bool)
    for lo, hi in closed or []:
        lo_t, hi_t = pd.Timestamp(lo, tz="UTC"), pd.Timestamp(hi, tz="UTC") + pd.Timedelta(days=1)
        ok &= ~((dates >= lo_t) & (dates < hi_t)).to_numpy()
    return ok


def walk(m: pd.DataFrame, p: Params, state: State | None = None, champ: dict | None = None,
         closed: list | None = None, on_season=None):
    """Go through matches in date order: predict each, then update on it if played.

    champ   season label -> {club: Championship goal difference per game} for the
            season before it (to seat promoted clubs)
    closed  date ranges with no crowds
    Returns (state, lam_h, lam_a): the pre-match expectations, strictly out of sample.
    """
    st = state or State(mu=p.mu, home=p.home)
    n = len(m)
    lam_h, lam_a = np.empty(n), np.empty(n)
    seasons = m["season"].to_numpy()
    season_teams = {s: sorted(set(g["home_id"]) | set(g["away_id"])) for s, g in m.groupby("season")}
    crowd = crowds(m["date"], closed or [])
    decay = 1.0 - 1.0 / SCALE_MEMORY
    for c in ("home_xg", "away_xg", "home_xg_even", "away_xg_even"):
        if c not in m:
            m = m.assign(**{c: np.nan})
    cols = ["home_id", "away_id", "hg", "ag", "hs", "as_", "hst", "ast", "hc", "ac", "hr", "ar", "played",
            "home_xg", "away_xg", "home_xg_even", "away_xg_even"]
    for i, r in enumerate(m[cols].itertuples(index=False)):
        s = seasons[i]
        if st.season != s:
            if on_season:
                on_season(st, s)
            st.new_season(s, season_teams[s], p, (champ or {}).get(s))
        lh, la = st.lambdas(r.home_id, r.away_id, p, crowd=bool(crowd[i]))
        lam_h[i], lam_a[i] = lh, la
        if not r.played:
            continue
        oh, oa = float(r.hg), float(r.ag)
        sh = shot_measure(r.hs, r.hst, r.hc, p)
        sa = shot_measure(r.as_, r.ast, r.ac, p)
        if sh is not None and sa is not None:
            scale = st.scale
            if scale is not None:
                oh = (1 - p.w_goals_old) * sh * scale + p.w_goals_old * r.hg
                oa = (1 - p.w_goals_old) * sa * scale + p.w_goals_old * r.ag
            st.goals = st.goals * decay + r.hg + r.ag
            st.shots = st.shots * decay + sh + sa
        if p.use_xg and not np.isnan(r.home_xg) and not np.isnan(r.away_xg):
            xh = r.home_xg_even + p.beta * (r.home_xg - r.home_xg_even)
            xa = r.away_xg_even + p.beta * (r.away_xg - r.away_xg_even)
            sx = st.scale_xg
            if sx is not None:
                oh = (1 - p.w_goals) * xh * sx + p.w_goals * r.hg
                oa = (1 - p.w_goals) * xa * sx + p.w_goals * r.ag
            st.xgoals = st.xgoals * decay + r.hg + r.ag
            st.xg = st.xg * decay + xh + xa
        red = (r.hr or 0) + (r.ar or 0) if not (np.isnan(r.hr) or np.isnan(r.ar)) else 0
        w = p.red_w if red > 0 else 1.0
        gh, ga = st.games.get(r.home_id, 0), st.games.get(r.away_id, 0)
        kh = p.k * w * (1 + p.k_early * np.exp(-gh / EARLY_GAMES))   # step for the home side's ratings
        ka = p.k * w * (1 + p.k_early * np.exp(-ga / EARLY_GAMES))
        eh, ea = oh - lh, oa - la
        st.a[r.home_id] += kh * eh
        st.d[r.away_id] -= ka * eh
        st.a[r.away_id] += ka * ea
        st.d[r.home_id] -= kh * ea
        st.games[r.home_id] = gh + 1
        st.games[r.away_id] = ga + 1
        st.mu += p.mu_rate * (eh + ea) / 2
        if crowd[i]:
            st.home += p.home_rate * ((r.hg - lh) - (r.ag - la)) / 2
    return st, lam_h, lam_a
