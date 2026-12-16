"""Our own expected-goals model, from ESPN's shot-by-shot commentary.

Each attempt is described by where it was taken from (very close range, the six
yard box, the centre of the box, the side of the box, a difficult angle, outside
the box, long range, the penalty spot), the body part (foot or head) and how it
came about (a cross, a through ball, a corner, another set piece). Direct free
kicks and fast breaks are not used: the commentary words those goals
differently from the misses, so they would give the result away. A logistic regression on those codes gives each attempt's
chance of being scored; a team's expected goals in a match are the sum.

The commentary has no shot co-ordinates, so this is coarser than the xG of a
data company, but it is consistent from 2013-14 on, when ESPN's commentary
covers every match in one style. Earlier seasons (and any match whose
commentary does not account for every goal) use the shot counts instead.

Because the score before every attempt is known, expected goals are also kept
for attempts taken while the score was level: trailing teams pile on weak shots
and leading teams sit back, so the rating model counts the rest for less.
"""
from __future__ import annotations

import csv
import json

import numpy as np
import pandas as pd
from scipy.optimize import minimize

from .paths import CONFIG, RAW
from .teams import link

DIR = RAW / "espn"
FIRST = "2013-14"                 # the first season with complete commentary
GOAL = {"goal", "pen_goal"}
ZONES = ["vcr", "six", "cb", "side", "angle", "out", "long", "pen"]   # no location given: counted as "cb"
ASSISTS = ["none", "pass", "through", "cross", "headpass", "corner", "setpiece"]
# Goals from a direct free kick or a fast break are described in other words than the
# misses (not one direct free kick in the commentary is recorded as a goal), so those two
# codes would leak the result. They are counted as an ordinary attempt instead.
NOT_USED = {"dfk": "none", "fastbreak": "pass"}
BOX = ["vcr", "six", "cb", "side"]
L2 = 1.0                          # light ridge penalty on every weight but the intercept


def seasons() -> list[str]:
    return sorted(p.name.replace("-matches.csv", "") for p in DIR.glob("*-matches.csv"))


def load(labels=None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(matches, attempts) for the seasons from FIRST on, keeping only matches whose
    commentary accounts for every goal."""
    ms, ss = [], []
    for s in labels or seasons():
        if s < FIRST:
            continue
        m = pd.read_csv(DIR / f"{s}-matches.csv", dtype={"id": str})
        sh = pd.read_csv(DIR / f"{s}-shots.csv", dtype={"id": str})
        m["season"] = s
        sh["season"] = s
        ms.append(m)
        ss.append(sh)
    if not ms:
        return pd.DataFrame(), pd.DataFrame()
    m, sh = pd.concat(ms, ignore_index=True), pd.concat(ss, ignore_index=True)
    scored = sh[sh["result"].isin(GOAL | {"own_goal"})].groupby("id").size()
    m["parsed"] = m["id"].map(scored).fillna(0).astype(int)
    m["complete"] = (m["parsed"] == m["hg"] + m["ag"]) & (m["attempts"] >= 5)
    ok = set(m.loc[m["complete"], "id"])
    sh = sh[sh["id"].isin(ok) & (sh["result"] != "own_goal") & sh["side"].isin(["H", "A"])].copy()
    return m, sh


def design(sh: pd.DataFrame) -> tuple[np.ndarray, list[str]]:
    """One row per attempt: intercept, zone, header, other body part, set-up, header x box zone."""
    cols, names = [np.ones(len(sh))], ["intercept"]
    # an attempt with no location (mostly goals described only by where the ball went in)
    # is counted as an ordinary shot from the centre of the box, so the result cannot leak in
    z = sh["zone"].fillna("unk").replace({"unk": "cb", "": "cb"}).to_numpy()
    a = sh["assist"].fillna("none").replace(NOT_USED).to_numpy()
    head = (sh["body"] == "head").to_numpy()
    other = (sh["body"] == "other").to_numpy()
    for x in ZONES[1:]:
        cols.append((z == x).astype(float)); names.append(f"zone:{x}")
    cols.append(head.astype(float)); names.append("head")
    cols.append(other.astype(float)); names.append("other_body")
    for x in ASSISTS[1:]:
        cols.append((a == x).astype(float)); names.append(f"assist:{x}")
    for x in BOX:
        cols.append(((z == x) & head).astype(float)); names.append(f"head:{x}")
    return np.column_stack(cols), names


def fit(sh: pd.DataFrame) -> dict:
    X, names = design(sh)
    y = sh["result"].isin(GOAL).to_numpy(float)
    pen = np.r_[0.0, np.full(X.shape[1] - 1, L2)]

    def nll(w):
        z = X @ w
        ll = y * z - np.logaddexp(0, z)
        return -ll.sum() + 0.5 * (pen * w * w).sum()

    def grad(w):
        p = 1 / (1 + np.exp(-(X @ w)))
        return -X.T @ (y - p) + pen * w

    w0 = np.zeros(X.shape[1])
    w0[0] = np.log(y.mean() / (1 - y.mean()))
    res = minimize(nll, w0, jac=grad, method="L-BFGS-B")
    return {"weights": dict(zip(names, map(float, res.x))), "attempts": int(len(y)), "goals": int(y.sum()),
            "seasons": [str(sh["season"].min()), str(sh["season"].max())]}


def predict(sh: pd.DataFrame, model: dict) -> np.ndarray:
    X, names = design(sh)
    w = np.array([model["weights"].get(n, 0.0) for n in names])
    return 1 / (1 + np.exp(-(X @ w)))


def per_match(m: pd.DataFrame, sh: pd.DataFrame, model: dict) -> pd.DataFrame:
    """Expected goals per match and side: all attempts, and attempts taken while level."""
    sh = sh.assign(xg=predict(sh, model))
    sh["level"] = sh["score_h"] == sh["score_a"]
    g = sh.groupby(["id", "side"])
    tot = g["xg"].sum().unstack(fill_value=0.0)
    lev = sh[sh["level"]].groupby(["id", "side"])["xg"].sum().unstack(fill_value=0.0)
    out = m.loc[m["complete"], ["id", "season", "date", "home", "away", "hg", "ag"]].set_index("id")
    for side, col in (("H", "home"), ("A", "away")):
        out[f"{col}_xg"] = tot.get(side, pd.Series(dtype=float)).reindex(out.index).fillna(0.0)
        out[f"{col}_xg_even"] = lev.get(side, pd.Series(dtype=float)).reindex(out.index).fillna(0.0)
    return out.reset_index()


def model_path(name: str = "xg.json"):
    return CONFIG / name


def load_model(name: str = "xg.json") -> dict | None:
    p = model_path(name)
    try:
        return json.loads(p.read_text()) if p.exists() else None
    except json.JSONDecodeError:
        return None


def attach(fd: pd.DataFrame, model: dict | None) -> pd.DataFrame:
    """Add home_xg, away_xg, home_xg_even, away_xg_even to the football-data match
    table (NaN where there is no complete commentary), matched on season and clubs."""
    fd = fd.copy()
    for c in ("home_xg", "away_xg", "home_xg_even", "away_xg_even"):
        fd[c] = np.nan
    if not model:
        return fd
    m, sh = load()
    if m.empty:
        return fd
    pm = per_match(m, sh, model)
    keyed = {}
    for s, g in pm.groupby("season"):
        names = sorted(set(g["home"]) | set(g["away"]))
        fdn = sorted(set(fd.loc[fd["season"] == s, "home_id"]) | set(fd.loc[fd["season"] == s, "away_id"]))
        to_fd = link(names, fdn)
        for r in g.itertuples(index=False):
            h, a = to_fd.get(r.home), to_fd.get(r.away)
            if h and a:
                keyed[(s, h, a)] = (r.home_xg, r.away_xg, r.home_xg_even, r.away_xg_even, r.hg, r.ag)
    idx = []
    vals = []
    for i, r in enumerate(fd[["season", "home_id", "away_id", "hg", "ag"]].itertuples(index=False)):
        v = keyed.get((r.season, r.home_id, r.away_id))
        if v and (np.isnan(r.hg) or (v[4] == r.hg and v[5] == r.ag)):     # the same match, same score
            idx.append(i)
            vals.append(v[:4])
    if idx:
        arr = np.array(vals, float)
        for k, c in enumerate(("home_xg", "away_xg", "home_xg_even", "away_xg_even")):
            fd.iloc[idx, fd.columns.get_loc(c)] = arr[:, k]
    return fd


def refit(train_last: str | None = None, name: str = "xg.json") -> dict:
    """Fit on every complete season up to train_last (all of them if None) and save."""
    labels = [s for s in seasons() if s >= FIRST and (train_last is None or s <= train_last)]
    _, sh = load(labels)
    model = fit(sh)
    p = model_path(name)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(model, indent=2) + "\n")
    return model
