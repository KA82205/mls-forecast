"""Checks for the Premier League model: parsing, name matching, expected goals,
ratings and the season simulation, on small synthetic inputs."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from epl import fetch as F  # noqa: E402
from epl import xg as XG  # noqa: E402
from epl.espn import parse_summary  # noqa: E402
from epl.ratings import Params, State, walk  # noqa: E402
from epl.season import dc_sample, simulate  # noqa: E402
from epl.teams import link, norm  # noqa: E402
from mls.dixon_coles import score_matrix  # noqa: E402

CFG = {"points": {"win": 3, "draw": 1}, "tiebreakers": ["points", "goal_diff", "goals_for"],
       "places": [{"key": "champion", "from": 1, "to": 1}, {"key": "top4", "from": 1, "to": 4},
                  {"key": "relegated", "from": 18, "to": 20}]}


def test_seasons():
    assert F.code("2025-26") == "2526" and F.code("1999-00") == "9900"
    assert F.season_of(pd.Timestamp("2026-12-16").date()) == "2026-27"
    assert F.season_of(pd.Timestamp("2027-05-20").date()) == "2026-27"
    assert F.season_of(pd.Timestamp("2027-07-01").date()) == "2027-28"


def test_csv_quirks():
    txt = "﻿Div,Date,HomeTeam,AwayTeam,FTHG,FTAG,HS,AS,HST,AST,,\nE0,19/08/00,Charlton,Man City,4,0,17,8,14,4,,\n,,,,\n"
    rows = F.parse(txt, "E0")
    assert len(rows) == 1 and rows[0]["HomeTeam"] == "Charlton" and rows[0]["FTHG"] == "4"
    assert rows[0]["PSCH"] == ""                       # a column the file does not have is blank


def test_source_down():
    """A download that fails keeps the saved file; with nothing saved it is an error."""
    import tempfile
    from datetime import date
    from unittest import mock

    import requests

    down = mock.Mock(side_effect=requests.exceptions.ReadTimeout("Read timed out."))
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(F, "RAW", Path(tmp)), \
            mock.patch.object(F.requests, "get", down), mock.patch.object(F.time, "sleep"):
        try:
            F.fetch(["2026-27"], date(2026, 12, 16))
        except requests.exceptions.ReadTimeout:
            pass
        else:
            raise AssertionError("nothing saved and nothing downloaded must be an error")
        for div in ("E0", "E1"):
            F.path(div, "2026-27").parent.mkdir(parents=True)
            F.path(div, "2026-27").write_text("saved")
        F.fetch(["2026-27"], date(2026, 12, 16))
        assert all(F.path(div, "2026-27").read_text() == "saved" for div in ("E0", "E1"))


def test_names():
    fd = ["Man City", "Man United", "Nott'm Forest", "Wolves", "Brighton", "Bournemouth", "Hull", "West Ham", "Tottenham"]
    espn = ["Manchester City", "Manchester United", "Nottingham Forest", "Wolverhampton Wanderers",
            "Brighton & Hove Albion", "AFC Bournemouth", "Hull City", "West Ham United", "Tottenham Hotspur"]
    got = link(fd, espn)
    assert got == dict(zip(fd, espn)), got
    assert norm("Man Utd") == norm("Manchester United")
    assert not link(["Manchester"], ["Manchester City", "Manchester United"])   # ambiguous: no guess


def test_commentary():
    def c(t, txt):
        return {"time": {"displayValue": t}, "text": txt}
    sm = {"header": {"competitions": [{"date": "2026-12-13T14:00Z", "competitors": [
        {"homeAway": "home", "score": "2", "team": {"id": "1", "displayName": "Arsenal"}},
        {"homeAway": "away", "score": "1", "team": {"id": "2", "displayName": "AFC Bournemouth", "shortDisplayName": "Bournemouth"}}]}]},
        "commentary": [
            c("9'", "Goal! Arsenal 1, Bournemouth 0. Kai Havertz (Arsenal) converts the penalty with a left footed shot."),
            c("14'", "Attempt missed. Rayan (Bournemouth) left footed shot from outside the box is too high. Assisted by Evanilson."),
            c("45'+2'", "Own Goal by James Hill, Bournemouth.  Arsenal 2, Bournemouth 0."),
            c("61'", "Goal! Arsenal 2, Bournemouth 1. Evanilson (Bournemouth) right footed shot from very close range following a fast break."),
            c("70'", "Attempt saved. Bukayo Saka (Arsenal) header from the centre of the box is saved. Assisted by Declan Rice with a cross following a corner."),
        ]}
    row, shots = parse_summary(sm)
    assert row["hg"] == 2 and row["ag"] == 1 and row["attempts"] == 4
    pen, miss, og, goal, head = shots
    assert (pen["result"], pen["zone"], pen["side"]) == ("pen_goal", "pen", "H")
    assert (miss["zone"], miss["assist"], miss["score_h"], miss["score_a"]) == ("out", "pass", 1, 0)
    assert og["result"] == "own_goal" and og["side"] == "H" and og["minute"] == 45.02
    assert (goal["zone"], goal["assist"], goal["side"], goal["score_h"]) == ("vcr", "fastbreak", "A", 2)
    assert (head["body"], head["zone"], head["assist"], head["score_a"]) == ("head", "cb", "corner", 1)


def test_xg_model():
    rng = np.random.default_rng(3)
    n = 20000
    zone = rng.choice(["vcr", "cb", "side", "out"], n, p=[0.1, 0.4, 0.2, 0.3])
    body = rng.choice(["right", "left", "head"], n, p=[0.45, 0.35, 0.2])
    rate = {"vcr": 0.4, "cb": 0.14, "side": 0.06, "out": 0.03}
    p = np.array([rate[z] for z in zone]) * np.where(body == "head", 0.7, 1.0)
    sh = pd.DataFrame({"zone": zone, "body": body, "assist": "pass", "season": "2020-21",
                       "result": np.where(rng.random(n) < p, "goal", "missed")})
    model = XG.fit(sh)
    got = XG.predict(sh, model)
    assert abs(got.sum() - (sh["result"] == "goal").sum()) < 5        # totals match
    for z in rate:                                                     # each zone close to its true rate
        k = (zone == z) & (body != "head")
        assert abs(got[k].mean() - rate[z]) < 0.02, (z, got[k].mean())
    unk = XG.predict(pd.DataFrame({"zone": ["unk"], "body": ["right"], "assist": ["pass"]}), model)[0]
    cb = XG.predict(pd.DataFrame({"zone": ["cb"], "body": ["right"], "assist": ["pass"]}), model)[0]
    assert abs(unk - cb) < 1e-9                                        # no location: an ordinary box shot


def synthetic_league(seasons=4, n=20, seed=5):
    rng = np.random.default_rng(seed)
    teams = [f"C{i:02d}" for i in range(n)]
    strength = rng.normal(0, 0.3, n)
    rows = []
    for s in range(seasons):
        day = pd.Timestamp(f"{2020 + s}-08-15", tz="UTC")
        pairs = [(i, j) for i in range(n) for j in range(n) if i != j]
        rng.shuffle(pairs)
        for k, (i, j) in enumerate(pairs):
            lh, la = np.exp(0.3 + 0.25 + strength[i] - strength[j]), np.exp(0.3 + strength[j] - strength[i])
            hg, ag = rng.poisson(lh), rng.poisson(la)
            rows.append({"date": day + pd.Timedelta(hours=6 * k), "season": F.label(2020 + s), "home_id": teams[i],
                         "away_id": teams[j], "hg": hg, "ag": ag, "hs": hg * 3 + rng.poisson(8), "as_": ag * 3 + rng.poisson(6),
                         "hst": hg + rng.poisson(3), "ast": ag + rng.poisson(2), "hc": rng.poisson(5), "ac": rng.poisson(4),
                         "hr": 0, "ar": 0, "played": True})
    return pd.DataFrame(rows), teams, strength


def test_ratings_learn():
    m, teams, strength = synthetic_league()
    st, lh, la = walk(m, Params(k=0.04, carry=1.0))
    net = np.array([st.a[t] + st.d[t] for t in teams])
    assert np.corrcoef(net, strength)[0, 1] > 0.85
    assert np.all(np.isfinite(lh)) and np.all(lh > 0)


def test_promoted_seat():
    st = State(a={"A": 0.2, "B": -0.1}, d={"A": 0.1, "B": -0.1}, teams={"A", "B"})
    p = Params(carry=1.0, prom_pen=0.3, prom_slope=0.2)
    st.new_season("x", ["A", "C"], p, {"C": 1.7})                    # C up with +1.7 a game
    assert abs(np.mean([st.a["A"], st.a["C"]])) < 1e-12              # re-centred
    assert st.a["A"] - st.a["C"] > 0                                  # still below an established club
    assert abs((st.a["A"] - st.a["C"]) - (0.2 - (-0.3 + 0.2 * (1.7 - 0.7)))) < 1e-9


def test_dc_sample_matches_grid():
    rng = np.random.default_rng(1)
    lh, la, rho = 1.6, 1.1, -0.07
    hg, ag = dc_sample(np.full(200000, lh), np.full(200000, la), rho, rng)
    P = score_matrix(lh, la, rho)
    for x, y in ((0, 0), (1, 1), (1, 0), (2, 1)):
        assert abs(np.mean((hg == x) & (ag == y)) - P[x, y]) < 0.004


def test_simulation():
    teams = [f"C{i:02d}" for i in range(20)]
    base = {t: {"pts": 0, "w": 0, "gf": 0, "ga": 0} for t in teams}
    base["C00"]["pts"] = 30                                           # a big head start
    fixtures = [(h, a) for h in teams for a in teams if h != a][:200]
    lam = lambda h, a: (1.5, 1.2)
    for sigma in (0.0, 0.15):
        out = simulate(teams, base, fixtures, lam, -0.05, CFG, n=3000, sigma=sigma)
        pos = np.array([out[t]["pos"] for t in teams])
        assert np.allclose(pos.sum(axis=0), 1) and np.allclose(pos.sum(axis=1), 1)
        assert abs(sum(out[t]["champion"] for t in teams) - 1) < 1e-9
        assert abs(sum(out[t]["relegated"] for t in teams) - 3) < 1e-9
        assert out["C00"]["champion"] > 0.9


def main():
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)


if __name__ == "__main__":
    main()
