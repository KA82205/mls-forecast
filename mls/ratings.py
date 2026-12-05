"""Team ratings driven by a per-match performance (pressure) index.

Each team has an attack rating a and a defence rating d on the log-goals scale.
Before a match the model expects

    lam_home = exp(mu + home + a[home] - d[away])
    lam_away = exp(mu        + a[away] - d[home])

After the match each side gets a performance score in goal units (see
`performance`), and both ratings move toward it in proportion to the miss:

    a[team]     += k * (perf_for - lam_for)
    d[opponent] -= k * (perf_for - lam_for)

That is a stochastic-gradient step on a Poisson likelihood, so ratings settle
where each team's expected goals match what its performances say.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict

import numpy as np
import pandas as pd


@dataclass
class Params:
    mu: float = 0.33          # log of league-average goals per team per game (~1.4)
    home: float = 0.35        # starting home-field edge on the log scale
    k: float = 0.045          # how far one match moves a rating
    carry: float = 0.70       # share of a rating kept from one season to the next
    exp_pen: float = 0.08     # starting deficit for an expansion team
    beta: float = 0.55        # weight on xG taken while not level (game-state discount)
    w_goals: float = 0.30     # actual goals vs xG in the performance score
    w_press: float = 0.10     # goals per season-SD of buildup g+ (territory/pressure)
    w_vert: float = 0.00      # weight on pass verticality (territory); fit or leave 0
    rho: float = -0.07        # Dixon-Coles low-score correction
    mu_rate: float = 0.002    # how fast the league scoring level drifts
    home_rate: float = 0.002  # how fast the home edge drifts (MLS home edge has shrunk)

    def to_dict(self):
        return asdict(self)


FIT_KEYS = ["home", "home_rate", "k", "carry", "exp_pen", "beta", "w_goals", "w_press", "rho"]
BOUNDS = {"home": (0.0, 0.5), "k": (0.005, 0.15), "carry": (0.2, 1.0), "exp_pen": (0.0, 0.4),
          "beta": (0.0, 1.0), "w_goals": (0.0, 1.0), "w_press": (0.0, 0.6), "rho": (-0.25, 0.1),
          "w_vert": (0.0, 0.2), "home_rate": (0.0, 0.02)}


def _nz(x, default):
    return default if x is None or (isinstance(x, float) and np.isnan(x)) else x


def performance(goals, xg, xg_even, gplus, gplus_mean, vert, vert_mean, p: Params,
                gplus_sd: float = 1.0) -> float:
    """One team's output in one match, in goal units.

    xG while level counts fully; xG while ahead or behind counts at `beta`,
    because trailing teams pile on shots and leading teams sit back.
    Then a share `w_goals` of real goals is blended in (finishing is partly
    skill), and buildup g+ above league average adds the pressure that did
    not turn into shots.
    """
    xg = _nz(xg, None)
    if xg is None:  # no xG for this game: fall back to goals
        base = float(goals)
    else:
        xe = _nz(xg_even, None)
        xg_adj = xg if xe is None else xe + p.beta * max(xg - xe, 0.0)
        # rescale so the discount does not shrink the league scoring level
        xg_adj *= 1.0 / (0.5 + 0.5 * p.beta) if xe is not None else 1.0
        base = (1 - p.w_goals) * xg_adj + p.w_goals * goals
    gp = _nz(gplus, None)
    if gp is not None and p.w_press:
        base += p.w_press * (gp - gplus_mean) / gplus_sd  # standardised within season
    vt = _nz(vert, None)
    if vt is not None and p.w_vert:
        base += p.w_vert * (vt - vert_mean)
    return max(base, 0.05)


@dataclass
class State:
    a: dict = field(default_factory=dict)
    d: dict = field(default_factory=dict)
    mu: float = 0.33
    home: float | None = None
    season: int | None = None
    gplus_mean: float = 0.0
    vert_mean: float = 0.0

    def lambdas(self, home_id, away_id, p: Params, neutral: bool = False):
        h = 0.0 if neutral else (p.home if self.home is None else self.home)
        lh = np.exp(self.mu + h + self.a.get(home_id, 0.0) - self.d.get(away_id, 0.0))
        la = np.exp(self.mu + self.a.get(away_id, 0.0) - self.d.get(home_id, 0.0))
        return float(lh), float(la)

    def new_season(self, season: int, teams, p: Params):
        for t in list(self.a):
            self.a[t] *= p.carry
            self.d[t] *= p.carry
        for t in teams:
            if t not in self.a:
                self.a[t] = -p.exp_pen
                self.d[t] = -p.exp_pen
        # keep ratings centred so mu carries the league level
        ca = np.mean([self.a[t] for t in teams])
        cd = np.mean([self.d[t] for t in teams])
        for t in self.a:
            self.a[t] -= ca
            self.d[t] -= cd
        self.season = season


def walk(matches: pd.DataFrame, p: Params, state: State | None = None, record: bool = True):
    """Go through matches in date order: predict, then update on played games.

    Returns (state, lam_h, lam_a) where lam_* hold the pre-match expectations
    for every row (NaN-free), so predictions are strictly out of sample.
    """
    st = state or State(mu=p.mu, home=p.home)
    n = len(matches)
    lam_h = np.empty(n)
    lam_a = np.empty(n)
    seasons = matches["season"].to_numpy()
    season_teams = matches.groupby("season").apply(
        lambda g: set(g["home_id"]) | set(g["away_id"])).to_dict()
    # league means for the pressure inputs, per season
    gmean = matches.groupby("season").apply(
        lambda g: np.nanmean(np.r_[g["home_gplus"], g["away_gplus"]])
        if g[["home_gplus", "away_gplus"]].notna().any().any() else 0.0).to_dict()
    gsd = matches.groupby("season").apply(
        lambda g: np.nanstd(np.r_[g["home_gplus"], g["away_gplus"]])
        if g[["home_gplus", "away_gplus"]].notna().any().any() else 1.0).to_dict()
    vmean = matches.groupby("season").apply(
        lambda g: np.nanmean(np.r_[g["home_vert"], g["away_vert"]])
        if g[["home_vert", "away_vert"]].notna().any().any() else 0.0).to_dict()

    cols = ["home_id", "away_id", "hg", "ag", "home_xg", "away_xg", "home_xg_even", "away_xg_even",
            "home_gplus", "away_gplus", "home_vert", "away_vert", "played", "minutes"]
    for i, r in enumerate(matches[cols].itertuples(index=False)):
        s = int(seasons[i])
        if st.season != s:
            st.new_season(s, season_teams[s], p)
        lh, la = st.lambdas(r.home_id, r.away_id, p)
        lam_h[i], lam_a[i] = lh, la
        if not r.played:
            continue
        g_m, v_m = gmean.get(s, 0.0), vmean.get(s, 0.0)
        g_s = gsd.get(s, 1.0) or 1.0
        oh = performance(r.hg, r.home_xg, r.home_xg_even, r.home_gplus, g_m, r.home_vert, v_m, p, g_s)
        oa = performance(r.ag, r.away_xg, r.away_xg_even, r.away_gplus, g_m, r.away_vert, v_m, p, g_s)
        # games that went to extra time: scale output back to ~90 minutes
        mins = _nz(r.minutes, 95.0)
        if mins > 110:
            oh *= 95.0 / mins
            oa *= 95.0 / mins
        eh, ea = oh - lh, oa - la
        st.a[r.home_id] += p.k * eh
        st.d[r.away_id] -= p.k * eh
        st.a[r.away_id] += p.k * ea
        st.d[r.home_id] -= p.k * ea
        st.mu += p.mu_rate * (eh + ea) / 2
        # home sides out-scoring expectations relative to away sides -> edge grows.
        # Driven by actual goals: recent MLS home teams have finished below their xG.
        st.home += p.home_rate * ((r.hg - lh) - (r.ag - la)) / 2
    return st, lam_h, lam_a
