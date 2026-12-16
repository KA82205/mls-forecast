"""Walk-forward back-test, calibration and parameter fitting for the Premier League.

Every prediction is made before the match from earlier matches only. Scores are
the same as the MLS model's (log loss, Brier, ranked probability score), and the
held-out seasons are also scored for the bookmakers' closing odds, the hardest
benchmark there is. The market is never an input to the model.
"""
from __future__ import annotations

import json
from dataclasses import replace

import numpy as np
import pandas as pd
from scipy.optimize import minimize

from mls.backtest import calibration, metrics, outcomes  # noqa: F401  (shared scoring)
from mls.dixon_coles import wdl_vec

from . import fetch as F
from . import xg as XG
from .data import championship_gd
from .paths import CONFIG
from .ratings import BOUNDS, FIT_KEYS, Params, walk


def league_cfg() -> dict:
    try:
        return json.loads((CONFIG / "league.json").read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def champ_priors(labels) -> dict:
    """season -> {club: Championship goal difference per game the season before}."""
    out = {}
    for s in labels:
        prev = F.label(F.start_year(s) - 1)
        out[s] = championship_gd(prev)
    return out


class Context:
    """Everything a walk needs besides the parameters, worked out once. `xg_model`
    is the expected-goals model to use (fit only on training seasons in a back-test)."""

    def __init__(self, m: pd.DataFrame, xg_model: dict | None = None):
        self.m = XG.attach(m, xg_model) if xg_model else m
        self.labels = sorted(m["season"].unique())
        self.champ = champ_priors(self.labels)
        self.closed = league_cfg().get("no_crowds", [])
        self.Y = outcomes(m)

    def predict(self, p: Params) -> np.ndarray:
        _, lh, la = walk(self.m, p, champ=self.champ, closed=self.closed)
        return wdl_vec(lh, la, p.rho)

    def mask(self, seasons) -> np.ndarray:
        return (self.m["played"] & self.m["season"].isin(list(seasons))).to_numpy()

    def evaluate(self, p: Params, seasons) -> dict:
        P = self.predict(p)
        k = self.mask(seasons)
        return metrics(P[k], self.Y[k])

    def market(self, seasons) -> tuple[dict, np.ndarray]:
        """Scores of the bookmakers' closing odds on the matches that have them."""
        k = self.mask(seasons) & self.m["p_home"].notna().to_numpy()
        P = self.m.loc[k, ["p_home", "p_draw", "p_away"]].to_numpy(float)
        return metrics(P, self.Y[k]), k


HALF_LIFE = 8   # seasons, if recent seasons are weighted more in a fit (tested: no better, so off by default)


def season_weights(m: pd.DataFrame, seasons, half_life: float | None = HALF_LIFE) -> np.ndarray:
    """Weight of each match in the fit: recent seasons count more, because the model
    forecasts the game as it is now (the home edge, for one, has shrunk since 2020)."""
    order = {s: i for i, s in enumerate(sorted(seasons))}
    last = len(order) - 1
    idx = m["season"].map(order).to_numpy(dtype=float)
    if not half_life:
        return np.ones(len(m))
    return np.where(np.isnan(idx), 0.0, 0.5 ** ((last - np.nan_to_num(idx)) / half_life))


def weighted_log_loss(P: np.ndarray, Y: np.ndarray, w: np.ndarray) -> float:
    return float(-np.sum(w * np.log(np.sum(P * Y, axis=1) + 1e-12)) / np.sum(w))


def fit(ctx: Context, train, p0: Params | None = None, keys=FIT_KEYS, maxiter: int = 1500,
        half_life: float | None = None) -> Params:
    """Minimise out-of-sample log loss on the training seasons (the first is burn-in),
    recent seasons weighted more."""
    p0 = p0 or Params()
    scored = sorted(train)[1:]
    k = ctx.mask(scored)
    w = season_weights(ctx.m, scored, half_life)[k]
    lo = np.array([BOUNDS[x][0] for x in keys])
    hi = np.array([BOUNDS[x][1] for x in keys])

    def to_params(x):
        return replace(p0, **dict(zip(keys, np.clip(x, lo, hi))))

    def loss(x):
        P = ctx.predict(to_params(x))
        return weighted_log_loss(P[k], ctx.Y[k], w)

    x0 = np.array([getattr(p0, x) for x in keys])
    res = minimize(loss, x0, method="Nelder-Mead",
                   options={"maxiter": maxiter, "xatol": 1e-3, "fatol": 1e-6, "adaptive": True})
    return to_params(res.x)


def ablation(ctx: Context, p: Params, test) -> pd.DataFrame:
    """Does each input earn its place? The fitted model with pieces removed."""
    variants = {
        "full model": p,
        "shot counts instead of our xG": replace(p, use_xg=False, w_goals_old=p.w_goals),
        "goals only (no xG or shots)": replace(p, w_goals=1.0, w_goals_old=1.0),
        "no game-state discount": replace(p, beta=1.0),
        "no off-target shots": replace(p, r_off=0.0),
        "no corners": replace(p, r_corner=0.0),
        "red cards count fully": replace(p, red_w=1.0),
        "no early-season boost": replace(p, k_early=0.0),
        "promoted clubs all alike": replace(p, prom_slope=0.0),
        "plain Poisson (rho=0)": replace(p, rho=0.0),
    }
    return pd.DataFrame({k: ctx.evaluate(v, test) for k, v in variants.items()}).T
