"""Walk-forward backtest, calibration check and parameter fitting.

Every prediction is made before the match using only earlier matches, so the
scores here are honest out-of-sample numbers.

Calibration: predictions are bucketed (e.g. every game the model gave a
25-30% draw chance) and the actual frequency in each bucket is compared with
the average prediction. A calibrated model's draws happen as often as it says.
"""
from __future__ import annotations

from dataclasses import replace

import numpy as np
import pandas as pd
from scipy.optimize import minimize

from .dixon_coles import wdl_vec
from .ratings import BOUNDS, FIT_KEYS, Params, walk


def outcomes(m: pd.DataFrame) -> np.ndarray:
    """One-hot (home win, draw, away win) for the 90-minute result."""
    y = np.zeros((len(m), 3))
    y[np.arange(len(m)), np.select([m.hg > m.ag, m.hg == m.ag], [0, 1], 2)] = 1
    return y


def scoreable(m: pd.DataFrame) -> np.ndarray:
    """Played games whose recorded score is a 90-minute score.
    Knockout games that went to extra time are left out of scoring."""
    et = m["extra_time"] if "extra_time" in m else m["knockout"] & (m["minutes"].fillna(95) > 110)
    return (m["played"] & ~et).to_numpy()


def predict(m: pd.DataFrame, p: Params) -> np.ndarray:
    _, lh, la = walk(m, p)
    return wdl_vec(lh, la, p.rho)


def metrics(P: np.ndarray, Y: np.ndarray) -> dict:
    eps = 1e-12
    logloss = -np.mean(np.log(np.sum(P * Y, axis=1) + eps))
    brier = np.mean(np.sum((P - Y) ** 2, axis=1))
    # ranked probability score: outcomes are ordered home > draw > away
    cp, cy = np.cumsum(P, axis=1)[:, :2], np.cumsum(Y, axis=1)[:, :2]
    rps = np.mean(np.sum((cp - cy) ** 2, axis=1) / 2)
    return {"games": len(Y), "log_loss": logloss, "brier": brier, "rps": rps,
            "pred_home": P[:, 0].mean(), "pred_draw": P[:, 1].mean(), "pred_away": P[:, 2].mean(),
            "act_home": Y[:, 0].mean(), "act_draw": Y[:, 1].mean(), "act_away": Y[:, 2].mean()}


def calibration(P: np.ndarray, Y: np.ndarray, bins=None) -> pd.DataFrame:
    """Predicted vs actual frequency, by outcome and probability bucket."""
    rows = []
    for k, name in enumerate(["home", "draw", "away"]):
        b = bins if bins is not None else (np.arange(0.15, 0.36, 0.025) if name == "draw"
                                           else np.arange(0, 1.01, 0.1))
        cut = pd.cut(P[:, k], b)
        df = pd.DataFrame({"bucket": cut, "pred": P[:, k], "act": Y[:, k]})
        g = df.groupby("bucket", observed=True).agg(games=("act", "size"), predicted=("pred", "mean"),
                                                     actual=("act", "mean")).reset_index()
        g.insert(0, "outcome", name)
        rows.append(g)
    return pd.concat(rows, ignore_index=True)


def evaluate(m: pd.DataFrame, p: Params, seasons) -> dict:
    P = predict(m, p)
    mask = scoreable(m) & m["season"].isin(seasons).to_numpy()
    return metrics(P[mask], outcomes(m)[mask])


def fit(m: pd.DataFrame, train_seasons, p0: Params | None = None, keys=FIT_KEYS,
        maxiter: int = 400, objective: str = "log_loss") -> Params:
    """Fit parameters by minimising out-of-sample loss on the training seasons.
    The first season is burn-in (ratings start from zero) and is not scored."""
    p0 = p0 or Params()
    scored = sorted(train_seasons)[1:]
    Y = outcomes(m)
    mask = scoreable(m) & m["season"].isin(scored).to_numpy()
    lo = np.array([BOUNDS[k][0] for k in keys])
    hi = np.array([BOUNDS[k][1] for k in keys])

    def to_params(x):
        x = np.clip(x, lo, hi)
        return replace(p0, **dict(zip(keys, x)))

    def loss(x):
        P = predict(m, to_params(x))
        return metrics(P[mask], Y[mask])[objective]

    x0 = np.array([getattr(p0, k) for k in keys])
    res = minimize(loss, x0, method="Nelder-Mead",
                   options={"maxiter": maxiter, "xatol": 1e-3, "fatol": 1e-6})
    return to_params(res.x)


def ablation(m: pd.DataFrame, p: Params, test_seasons) -> pd.DataFrame:
    """Does each input earn its place? Score the fitted model with pieces removed."""
    variants = {
        "full model": p,
        "no pressure (g+)": replace(p, w_press=0.0),
        "no game-state discount": replace(p, beta=1.0),
        "goals only (no xG)": replace(p, w_goals=1.0, w_press=0.0),
        "xG only (no goals)": replace(p, w_goals=0.0),
        "plain Poisson (rho=0)": replace(p, rho=0.0),
    }
    return pd.DataFrame({k: evaluate(m, v, test_seasons) for k, v in variants.items()}).T
