"""End-to-end check on synthetic data shaped like the ASA API files.

Teams get hidden true strengths; games are drawn from them. The test checks
that the pipeline runs, probabilities are valid, the fitted model recovers a
sensible home edge, is roughly calibrated on held-out seasons, and that the
playoff maths matches the closed-form formulas.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mls import backtest as bt  # noqa: E402
from mls.data import load_all  # noqa: E402
from mls.dixon_coles import wdl  # noqa: E402
from mls.playoffs import best_of_three, match_advance, extra_time_wdl, Bracket, simulate_playoffs  # noqa: E402
from mls.ratings import Params, walk  # noqa: E402
from mls.simulate import simulate_season  # noqa: E402


def make_data(root: Path, seasons=range(2013, 2027), n_teams=20, seed=1):
    rng = np.random.default_rng(seed)
    teams = [f"T{i:02d}" for i in range(n_teams)]
    att = rng.normal(0, 0.18, n_teams)
    dfn = rng.normal(0, 0.18, n_teams)
    for s in seasons:
        att = 0.75 * att + rng.normal(0, 0.12, n_teams)  # off-season churn
        dfn = 0.75 * dfn + rng.normal(0, 0.12, n_teams)
        games, gx, even, gp = [], [], [], []
        day = pd.Timestamp(f"{s}-03-01")
        pairs = [(i, j) for i in range(n_teams) for j in range(n_teams) if i != j]
        rng.shuffle(pairs)
        for g_i, (i, j) in enumerate(pairs):
            att += rng.normal(0, 0.01, n_teams)  # in-season drift
            lh = np.exp(0.33 + 0.22 + att[i] - dfn[j])
            la = np.exp(0.33 + att[j] - dfn[i])
            hg, ag = rng.poisson(lh), rng.poisson(la)
            xh = lh * rng.gamma(8, 1 / 8)
            xa = la * rng.gamma(8, 1 / 8)
            gid = f"{s}-{g_i}"
            unplayed = s == max(seasons) and g_i >= len(pairs) - 60
            date = day + pd.Timedelta(hours=8 * g_i)
            games.append({"game_id": gid, "date_time_utc": f"{date} UTC", "home_score": None if unplayed else hg,
                          "away_score": None if unplayed else ag, "home_team_id": teams[i],
                          "away_team_id": teams[j], "expanded_minutes": 96, "season_name": s,
                          "knockout_game": False, "status": "PreMatch" if unplayed else "FullTime"})
            if unplayed:
                continue
            gx.append({"game_id": gid, "home_team_xgoals": xh, "away_team_xgoals": xa})
            for t, x, strength in ((teams[i], xh, att[i]), (teams[j], xa, att[j])):
                even.append({"game_id": gid, "team_id": t, "xgoals_for": x * rng.uniform(0.35, 0.65)})
                gp.append({"game_id": gid, "team_id": t,
                           "gplus_buildup": 0.8 + 1.2 * strength + rng.normal(0, 0.25),
                           "gplus_total": 0})
        d = root / str(s)
        d.mkdir(parents=True)
        pd.DataFrame(games).to_csv(d / "games.csv", index=False)
        pd.DataFrame(gx).to_csv(d / "game_xg.csv", index=False)
        pd.DataFrame(even).to_csv(d / "team_xg_even.csv", index=False)
        pd.DataFrame(gp).to_csv(d / "team_gplus.csv", index=False)
    return teams


def test_playoff_formulas():
    p = Params()
    lh, la = 1.6, 1.1
    w, d, _ = wdl(lh, la, p.rho)
    assert abs(match_advance(lh, la, p.rho, extra_time=False) - (w + d * 0.5)) < 1e-12
    ew, ed, _ = extra_time_wdl(lh, la)
    assert abs(match_advance(lh, la, p.rho, extra_time=True) - (w + d * (ew + ed * 0.5))) < 1e-12
    from mls.ratings import State
    st = State(a={"A": 0.2, "B": -0.1}, d={"A": 0.1, "B": 0.0}, mu=0.33)
    g1 = match_advance(*st.lambdas("A", "B", p), p.rho, False)
    g2 = 1 - match_advance(*st.lambdas("B", "A", p), p.rho, False)
    closed = g1 * g2 + g1 * (1 - g2) * g1 + (1 - g1) * g2 * g1
    assert abs(best_of_three(st, p, "A", "B") - closed) < 1e-12
    assert best_of_three(st, p, "A", "B", (1, 0)) > best_of_three(st, p, "A", "B")
    print(f"playoff formulas ok: single={g1:.3f} best-of-3={closed:.3f}")


def main():
    test_playoff_formulas()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        teams = make_data(root)
        m = load_all(range(2013, 2027), root)
        assert len(m) > 5000 and m["home_xg_even"].notna().mean() > 0.9
        p0 = Params()
        P = bt.predict(m, p0)
        assert np.allclose(P.sum(1), 1) and (P >= 0).all()

        p = bt.fit(m, range(2013, 2023), p0=Params(home=0.1, k=0.02, w_press=0.0), maxiter=250)
        print("fitted:", {k: round(v, 3) for k, v in p.to_dict().items()})
        test = range(2023, 2027)
        res = bt.evaluate(m, p, test)
        print({k: round(v, 4) for k, v in res.items()})
        assert 0.1 < p.home < 0.35, "home edge should be near the true 0.22"
        assert abs(res["pred_draw"] - res["act_draw"]) < 0.02, "draw rate should be calibrated"
        assert abs(res["pred_home"] - res["act_home"]) < 0.03
        base = bt.evaluate(m, Params(k=0.0, home=0.22), test)  # no ratings: home edge only
        assert res["log_loss"] < base["log_loss"], "ratings must beat a no-information model"
        print(f"log loss {res['log_loss']:.4f} vs no-information {base['log_loss']:.4f}")
        cal = bt.calibration(*[x[bt.scoreable(m) & m.season.isin(test).to_numpy()]
                               for x in (bt.predict(m, p), bt.outcomes(m))])
        print(cal[cal.games > 80].round(3).to_string(index=False))
        print(bt.ablation(m, p, test)[["log_loss", "rps", "pred_draw", "act_draw"]].round(4))

        st, _, _ = walk(m, p)
        cur = m[m.season == 2026]
        conf_of = {t: ("East" if i % 2 else "West") for i, t in enumerate(teams)}
        sim = simulate_season(cur, st, p, conf_of, n=400, spots=9)
        assert abs(sim["Champion"].sum() - 1) < 1e-9 and abs(sim["shield"].sum() - 1) < 1e-9
        assert abs(sim["playoffs"].sum() - 18) < 1e-9
        print(sim[["conference", "proj_points", "playoffs", "shield", "Champion"]].head(6).round(3))

        east = [t for t in sim.index if conf_of[t] == "East"][:9]
        west = [t for t in sim.index if conf_of[t] == "West"][:9]
        po = simulate_playoffs(st, p, Bracket(east, west, {}, decided={"E-WC": east[8]}), n=4000)
        assert po[east[7]]["R1"] == 0 and po[east[8]]["R1"] == 1
        assert abs(sum(v["Champion"] for v in po.values()) - 1) < 1e-9
        print("all checks passed")


if __name__ == "__main__":
    main()
