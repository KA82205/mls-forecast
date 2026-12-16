"""The rest of the Premier League season, played out many times.

Each remaining fixture is drawn from the Dixon-Coles scoreline model with today's
ratings. Ratings are not fixed, though: every simulated season first gives each
club a random shift in strength (spread `sigma`, on the log-goals scale), because
the model's ratings are estimates and clubs change over a season (injuries, the
January window, a new manager). Without it, a title race with twenty games left
looks more settled than it is. `sigma` is set from past seasons (see
epl/calibrate.py): the spread that made past forecasts of final points as
uncertain as they turned out to be.

Each simulated final table is ranked by the league's tiebreakers (points, goal
difference, goals scored; the rare tie beyond that is settled at random), giving
projected points and the chance of each finishing place.
"""
from __future__ import annotations

import numpy as np

from mls.dixon_coles import score_matrix
from mls.league import rank_key


def dc_sample(LH: np.ndarray, LA: np.ndarray, rho: float, rng: np.random.Generator):
    """Scorelines from the Dixon-Coles model with a different pair of means in every row
    (independent Poisson draws, accepted in proportion to the low-score correction)."""
    n = len(LH)
    hg, ag = np.empty(n, int), np.empty(n, int)
    todo = np.arange(n)
    while todo.size:
        lh, la = LH[todo], LA[todo]
        h, a = rng.poisson(lh), rng.poisson(la)
        tau = np.ones(todo.size)
        for (x, y), t in (((0, 0), 1 - lh * la * rho), ((0, 1), 1 + lh * rho),
                          ((1, 0), 1 + la * rho), ((1, 1), np.full(todo.size, 1 - rho))):
            k = (h == x) & (a == y)
            tau[k] = t[k]
        top = np.maximum.reduce([1 - lh * la * rho, 1 + lh * rho, 1 + la * rho,
                                 np.full(todo.size, 1 - rho), np.ones(todo.size)])
        ok = rng.random(todo.size) * top < np.clip(tau, 0, None)
        hg[todo[ok]], ag[todo[ok]] = h[ok], a[ok]
        todo = todo[~ok]
    return hg, ag


def simulate(ids: list[str], base: dict[str, dict], fixtures: list[tuple[str, str]], lambdas, rho: float,
             cfg: dict, n: int = 20000, sigma: float = 0.0, seed: int = 11) -> dict[str, dict]:
    """Play out the remaining fixtures n times from the current table `base`
    ({club: {"pts", "w", "gf", "ga"}}). Returns, per club: projected points and goal
    difference, the chance of each place in cfg["places"], and of each finishing position."""
    rng = np.random.default_rng(seed)
    T = len(ids)
    idx = {t: i for i, t in enumerate(ids)}
    win, draw = cfg["points"]["win"], cfg["points"]["draw"]
    col = lambda f: np.tile(np.array([base.get(t, {}).get(f, 0) for t in ids], float), (n, 1))
    pts, w, gf, ga = col("pts"), col("w"), col("gf"), col("ga")
    shift = rng.normal(0.0, sigma, (n, T)) if sigma > 0 else None
    for h, a in fixtures:
        if h not in idx or a not in idx:
            continue
        i, j = idx[h], idx[a]
        lh, la = lambdas(h, a)
        if shift is None:
            P = score_matrix(lh, la, rho)
            cdf = P.ravel().cumsum()
            k = np.minimum(np.searchsorted(cdf, rng.random(n) * cdf[-1]), cdf.size - 1)
            hg, ag = np.divmod(k, P.shape[1])
        else:
            f = np.exp((shift[:, i] - shift[:, j]) / 2)
            hg, ag = dc_sample(lh * f, la / f, rho, rng)
        gf[:, i] += hg; ga[:, i] += ag; gf[:, j] += ag; ga[:, j] += hg
        hw, aw, dr = hg > ag, ag > hg, hg == ag
        pts[:, i] += win * hw + draw * dr
        pts[:, j] += win * aw + draw * dr
        w[:, i] += hw
        w[:, j] += aw
    key = rank_key(pts, w, gf - ga, gf, cfg["tiebreakers"], noise=rng.random((n, T)))
    order = np.argsort(-key, axis=1)                 # order[s, r] = club in position r + 1
    pos = np.empty_like(order)
    pos[np.arange(n)[:, None], order] = np.arange(T)[None, :]
    dist = np.zeros((T, T))
    for r in range(T):
        dist[:, r] = np.bincount(order[:, r], minlength=T) / n
    out = {}
    for t, i in idx.items():
        row = {"proj_pts": float(pts[:, i].mean()), "proj_gd": float((gf[:, i] - ga[:, i]).mean()),
               "pts_lo": float(np.percentile(pts[:, i], 10)), "pts_hi": float(np.percentile(pts[:, i], 90)),
               "pos": dist[i].tolist()}
        for pl in cfg.get("places", []):
            lo, hi = pl["from"] - 1, pl["to"] - 1
            row[pl["key"]] = float(((pos[:, i] >= lo) & (pos[:, i] <= hi)).mean())
        out[t] = row
    return out
