"""Dixon-Coles scoreline model.

Goals for each side are Poisson with means lam_h and lam_a, with a correction
(rho) on the four low scores 0-0, 1-0, 0-1 and 1-1. Plain Poisson treats the
two teams' goals as independent and under-predicts 0-0 and 1-1 draws; a
negative rho fixes that.
"""
from __future__ import annotations

import numpy as np
from scipy.stats import poisson

MAX_GOALS = 10


def score_matrix(lam_h: float, lam_a: float, rho: float = 0.0, max_goals: int = MAX_GOALS) -> np.ndarray:
    """P[i, j] = probability the home side scores i and the away side j."""
    g = np.arange(max_goals + 1)
    p = np.outer(poisson.pmf(g, lam_h), poisson.pmf(g, lam_a))
    # Dixon-Coles low-score adjustment
    p[0, 0] *= 1 - lam_h * lam_a * rho
    p[0, 1] *= 1 + lam_h * rho
    p[1, 0] *= 1 + lam_a * rho
    p[1, 1] *= 1 - rho
    p = np.clip(p, 0, None)
    return p / p.sum()


def wdl(lam_h: float, lam_a: float, rho: float = 0.0) -> tuple[float, float, float]:
    """(home win, draw, away win) over 90 minutes."""
    p = score_matrix(lam_h, lam_a, rho)
    return float(np.tril(p, -1).sum()), float(np.trace(p)), float(np.triu(p, 1).sum())


def wdl_vec(lam_h: np.ndarray, lam_a: np.ndarray, rho: float = 0.0) -> np.ndarray:
    """Vectorised W/D/L for many games at once; returns an (n, 3) array."""
    g = np.arange(MAX_GOALS + 1)
    ph = poisson.pmf(g[None, :], lam_h[:, None])
    pa = poisson.pmf(g[None, :], lam_a[:, None])
    p = ph[:, :, None] * pa[:, None, :]
    p[:, 0, 0] *= 1 - lam_h * lam_a * rho
    p[:, 0, 1] *= 1 + lam_h * rho
    p[:, 1, 0] *= 1 + lam_a * rho
    p[:, 1, 1] *= 1 - rho
    p = np.clip(p, 0, None)
    p /= p.sum(axis=(1, 2), keepdims=True)
    tri_low = np.tril(np.ones((MAX_GOALS + 1,) * 2), -1).astype(bool)
    home = p[:, tri_low].sum(axis=1)
    draw = np.trace(p, axis1=1, axis2=2)
    return np.column_stack([home, draw, 1 - home - draw])


def sample_scores(lam_h: float, lam_a: float, rho: float, n: int, rng: np.random.Generator) -> np.ndarray:
    """Draw n scorelines from the Dixon-Coles matrix; returns an (n, 2) int array."""
    p = score_matrix(lam_h, lam_a, rho)
    idx = rng.choice(p.size, size=n, p=p.ravel())
    return np.column_stack(np.unravel_index(idx, p.shape))
