"""End-to-end check on synthetic data shaped like the ASA API files.

Teams get hidden true strengths; games are drawn from them. The test checks
that the pipeline runs, probabilities are valid, the fitted model recovers a
sensible home edge, is roughly calibrated on held-out seasons, and that the
playoff maths matches the closed-form formulas.
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mls import backtest as bt  # noqa: E402
from mls import explain  # noqa: E402
from mls import ext as EXT  # noqa: E402
from mls import market as MK  # noqa: E402
from mls.data import load_all  # noqa: E402
from mls.dixon_coles import wdl  # noqa: E402
from mls import league as L  # noqa: E402
from mls.playoffs import best_of_three, match_advance, extra_time_wdl  # noqa: E402
from mls.ratings import Params, State, walk  # noqa: E402
from mls.seasons import candidates, expand, validation_split  # noqa: E402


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


def test_seasons():
    from datetime import date
    assert sorted(["2027-28", "2026", "2027", "2028-29"]) == ["2026", "2027", "2027-28", "2028-29"]
    assert "2027" in candidates(date(2027, 3, 1)) and "2027-28" in candidates(date(2027, 9, 1))
    assert "2027-28" in candidates(date(2028, 3, 1))
    assert expand(["2013..2015"], [], date(2026, 1, 1)) == ["2013", "2014", "2015"]
    tr, te = validation_split([str(y) for y in range(2013, 2027)])
    assert tr[-1] == "2022" and te == ["2023", "2024", "2025", "2026"]
    cfg = L.load_config()
    assert L.format_for("2026-01-01", cfg).per_conference == 9
    assert L.format_for("2027-01-01", cfg).id == "sprint-2027"
    assert L.format_for("2027-07-15", cfg).id == cfg["default_format"]
    print("season labels and formats ok")


def test_bracket_resolution():
    """Fill a bracket from seeds and a few results, in both formats."""
    cfg = L.load_config()
    fmt = L.format_for("2026-01-01", cfg)
    east = [f"E{i}" for i in range(1, 10)]
    west = [f"W{i}" for i in range(1, 10)]
    better = {t: 100 - i for i, t in enumerate(east + west)}
    games = [  # 8 v 9 Wild Card won by 9 on penalties; 1 v 9 series 1-1 so far
        {"id": "g1", "date": "2026-11-01", "state": "post", "home": "E8", "away": "E9", "score": [1, 1],
         "pens": [3, 4], "winner": "E9"},
        {"id": "g2", "date": "2026-11-03", "state": "post", "home": "E1", "away": "E9", "score": [2, 0],
         "pens": [None, None], "winner": "E1"},
        {"id": "g3", "date": "2026-11-06", "state": "post", "home": "E9", "away": "E1", "score": [1, 0],
         "pens": [None, None], "winner": "E9"},
    ]
    b = L.resolve_bracket(fmt, ["East", "West"], {"East": east, "West": west}, better, games)
    assert b["East"]["WC"][0]["winner"] == "E9"
    r1 = b["East"]["R1"][0]
    assert r1["teams"] == ["E1", "E9"] and r1["wins"] == [1, 1] and r1["winner"] is None
    assert b["East"]["SF"][0]["teams"] == [None, None]
    sprint = L.format_for("2027-03-01", cfg)
    b2 = L.resolve_bracket(sprint, ["East", "West"], {"East": east[:8], "West": west[:8]}, better, [])
    assert [s["teams"] for s in b2["East"]["QF"]] == [["E1", "E8"], ["E4", "E5"], ["E2", "E7"], ["E3", "E6"]]
    assert "WC" not in b2["East"] and b2["Final"]["teams"] == [None, None]
    print("bracket resolution ok")


def test_breakdown():
    """The parts of a forecast add up exactly to it, the home edge is worth the same in
    every match of a kind, and attack and defence split the balance in proportion to their gaps."""
    p = Params()
    st = State(a={"X": 0.21, "Y": -0.08, "Z": 0.02}, d={"X": -0.05, "Y": 0.12, "Z": 0.3}, mu=0.25, home=0.28)
    lh, la = st.lambdas("X", "Y", p)

    def total(b):
        return np.array(b["base"]) + sum(np.array(v) for v in b["parts"].values())

    b = explain.breakdown(st, p, "X", "Y")
    assert np.allclose(total(b), wdl(lh, la, p.rho), atol=3e-4)
    assert abs(b["base"][0] - b["base"][2]) < 1e-9            # two average sides: no lean
    for v in b["parts"].values():
        assert abs(sum(v)) < 3e-4                              # a part only moves chance around
    assert b["parts"]["home"][0] > 0 > b["parts"]["home"][2]
    assert b["parts"]["home"] == explain.breakdown(st, p, "Z", "X")["parts"]["home"]
    # attack gap 0.29, defence gap -0.17: shares in that proportion
    ratio = b["parts"]["attack"][0] / b["parts"]["defence"][0]
    assert abs(ratio - 0.29 / -0.17) < 0.01, ratio

    for extra in (True, False):
        b = explain.breakdown(st, p, "X", "Y", knockout=True, extra_time=extra)
        assert b["base"] == [0.5, 0.5]
        assert abs(total(b)[0] - match_advance(lh, la, p.rho, extra_time=extra)) < 3e-4
        other = explain.breakdown(st, p, "Y", "Z", knockout=True, extra_time=extra)
        assert other["parts"]["home"] == b["parts"]["home"]

    M = L.Matchups(["X", "Y"], lambda h, a: st.lambdas(h, a, p), p.rho)
    rd = L.Round(key="R1", name="Round One", best_of=3, tie="penalties")
    for wins in ((0, 0), (1, 0), (0, 1), (1, 1)):
        want = float(M.advance(np.array([0]), np.array([1]), rd, wins)[0])     # X hosts games one and three
        for home, away in (("X", "Y"), ("Y", "X")):                            # the page of game one, or game two
            b = explain.breakdown(st, p, home, away, knockout=True, extra_time=False,
                                  series={"first": "X", "wins": wins})
            got = total(b)[0] if home == "X" else total(b)[1]
            assert abs(got - want) < 3e-4, (wins, home, got, want)
            assert b["series"]["first"] == ("home" if home == "X" else "away")
            assert b["series"]["wins"] == (list(wins) if home == "X" else list(wins[::-1]))
    # level sides: attack and defence change nothing; a high-scoring match-up still helps the host
    even = State(a={"X": 0.2, "Y": 0.2}, d={"X": 0.0, "Y": 0.0}, mu=0.25, home=0.28)
    b = explain.breakdown(even, p, "X", "Y", knockout=True)
    assert b["parts"]["attack"] == [0.0, 0.0] and b["parts"]["defence"] == [0.0, 0.0]
    assert b["parts"]["scoring"][0] > 0
    # gaps that cancel out: equal and opposite shares
    mixed = State(a={"X": 0.1, "Y": -0.1}, d={"X": -0.1, "Y": 0.1}, mu=0.25, home=0.28)
    b = explain.breakdown(mixed, p, "X", "Y", knockout=True)
    assert b["parts"]["attack"][0] > 0 and abs(b["parts"]["attack"][0] + b["parts"]["defence"][0]) < 1e-4

def test_workflows():
    """The data jobs publish whole folders, so no file the build writes is left out.

    The live job once listed files one by one and missed data/history.json: the
    first graded match left it unsaved, and every later run failed to publish.
    """
    wf = ROOT / ".github" / "workflows"
    live, upd = (wf / "live.yml").read_text(), (wf / "update.yml").read_text()
    assert (ROOT / ".github" / "scripts" / "publish.sh").exists()
    assert 'publish.sh "Update live data"' in live and "data docs/data\n" in live
    assert "data config output docs/data\n" in upd
    # while a match is on, live runs start each other; the update can start them too
    assert (ROOT / ".github" / "scripts" / "next-run.sh").exists()
    assert "next-run.sh" in live and "next-run.sh --now" in upd
    assert upd.rstrip().endswith("run: python run.py check")     # last, so that it holds nothing up
    assert "actions: write" in live and "group: live" in live and "group: update" in upd
    for text in (live, upd):
        assert "ref: main" in text and "pull --rebase" not in text
        assert "checkout@v4" not in text and "setup-python@v5" not in text   # Node 20 is retired


def test_table_matches():
    """A new season never starts from last season's table, even if ESPN still serves it."""
    from mls import site
    ids = ["a", "b"]
    now = {"a": {"played": 0}, "b": {"played": 0}}
    assert not site.table_matches({"a": {"played": 34}, "b": {"played": 34}}, now, ids)     # last season's
    assert site.table_matches({"a": {"played": 0}, "b": {"played": 0}}, now, ids)
    assert not site.table_matches({"a": {"played": 3}, "b": {"played": 4}}, {"a": {"played": 4}, "b": {"played": 4}}, ids)
    assert not site.table_matches({}, now, ids) and not site.table_matches({"a": {"played": 0}}, now, ids)


def test_venue_city():
    """The feed gives FC Dallas's ground as its own city; the site shows the real one."""
    assert EXT.venue_city("Toyota Stadium", "Toyota Stadium") == "Frisco, Texas"
    assert EXT.venue_city("BC Place", "Vancouver") == "Vancouver"
    assert EXT.venue_city("New Park", "new park ") is None and EXT.venue_city("New Park", None) is None


def test_watch():
    """How soon the data should be refreshed: often while a match is on or near, not at all otherwise."""
    from datetime import datetime, timedelta, timezone
    now = datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc)
    ev = lambda mins, state: {"date": (now + timedelta(minutes=mins)).strftime("%Y-%m-%dT%H:%MZ"), "state": state}
    w = lambda *evs: EXT.watch_wait({"events": {str(i): e for i, e in enumerate(evs)}}, now)
    assert w(ev(-30, "in")) == 10                                   # a match on
    assert w(ev(-60, "pre")) == 10                                  # past kickoff, not started yet: a late start
    assert w(ev(-300, "pre")) is None                               # long past and never started: postponed
    assert w(ev(60, "pre")) == 10 and w(ev(100, "pre")) == 10       # 90 minutes before kickoff, and just outside
    assert w(ev(110, "pre")) == 20 and w(ev(300, "pre")) == 30      # coming up: up to 30 minutes apart
    assert w(ev(11 * 60, "pre")) == 30 and w(ev(13 * 60, "pre")) is None   # nothing within 12 hours
    assert w(ev(-120, "post"), ev(-200, "post")) is None            # all done
    assert w(ev(-120, "post"), ev(-20, "in"), ev(600, "pre")) == 10
    assert w() is None


def test_market():
    """Polymarket market names: home side first, the Eastern-time match day, the club codes;
    and the identifiers of each match's prices: the Yes side of the three result markets, and
    who advances, matched to home and away by the clubs' names."""
    cfg = MK.config()
    assert cfg.get("provider") == "Polymarket" and len(set(cfg["codes"].values())) == len(cfg["codes"]) == 30
    assert cfg["prices"].startswith("https://clob.polymarket.com/") and "embed" not in json.dumps(cfg)
    assert MK.match_slug(cfg, "2026-12-06T00:30Z", "NE", "CLB") == "mls-ner-clb-2026-12-05"
    assert MK.match_slug(cfg, "2026-12-07T03:30Z", "VAN", "SJ") == "mls-vwh-sje-2026-12-06"
    assert MK.match_slug(cfg, "2026-12-06T00:30Z", "NE", "XXX") is None
    assert MK.cup_slug(cfg, 2026) == "mls-cup-winner-2026"
    slug = "mls-ner-clb-2026-12-05"
    mk = lambda suffix, title, ids, outcomes='["Yes", "No"]': {
        "slug": f"{slug}-{suffix}", "groupItemTitle": title, "outcomes": outcomes, "clobTokenIds": json.dumps(ids)}
    result = [mk("clb", "Columbus Crew", ["31", "30"]), mk("ner", "New England Revolution", ["11", "10"]),
              mk("draw", "Draw (New England Revolution vs. Columbus Crew)", ["21", "20"])]
    assert MK.tokens_from(result, slug, "ner", "clb") == {"home": "11", "draw": "21", "away": "31"}
    assert MK.tokens_from(result[:2], slug, "ner", "clb") == {}
    adv = {"outcomes": '["Columbus Crew", "New England Revolution"]', "clobTokenIds": '["41", "42"]'}
    assert MK.advance_tokens(adv, "New England Revolution", "Columbus Crew") == {"home": "42", "away": "41"}
    assert MK.advance_tokens({"outcomes": '["CF Montreal", "Toronto FC"]', "clobTokenIds": '["1", "2"]'},
                             "CF Montréal", "Toronto FC") == {"home": "1", "away": "2"}
    assert MK.advance_tokens(adv, "New England Revolution", "Nashville SC") == {}
    assert MK.advance_tokens(None, "New England Revolution", "Columbus Crew") == {}
    toks = {"result": {"home": "11", "draw": "21", "away": "31"}}
    found = {slug: {"ok": True, "tokens": toks}, "mls-dal-stl-2026-12-06": {"ok": False}, "mls-cup-winner-2026": {"ok": True}}
    link = MK.links(cfg, found, slug)
    assert link == {"provider": "Polymarket", "url": f"https://polymarket.com/event/{slug}", "tokens": toks}
    assert "tokens" not in MK.links(cfg, found, "mls-cup-winner-2026")
    assert MK.links(cfg, found, "mls-dal-stl-2026-12-06") is None and MK.links(cfg, {}, None) is None


def test_fetch():
    """Only new and updated matches are downloaded, the other saved rows stay as they are,
    and a source that stops answering leaves the saved files alone: the run carries on with
    them, and the check at its end fails once matches that finished days ago are missing."""
    import argparse
    import contextlib
    import io
    from datetime import date, datetime, timedelta, timezone
    from unittest import mock

    import requests

    import run
    from mls import fetch as F

    def game(i, day, updated="1", status="FullTime"):     # 01:30 UTC: the evening before in the US
        return {"game_id": f"g{i}", "date_time_utc": f"{day} 01:30:00 UTC", "home_team_id": "H", "away_team_id": "A",
                "home_score": 1, "away_score": 0, "status": status, "last_updated_utc": updated}

    first = date(2026, 3, 1)
    games = [game(i, first + timedelta(days=3 * i)) for i in range(40)][::-1]
    calls, down = [], set()

    def get(url, params=None, timeout=None):
        endpoint, q = url.removeprefix(F.BASE_URL), dict(params or {})
        calls.append((endpoint, q))
        if endpoint in down:
            raise requests.exceptions.ReadTimeout("Read timed out.")
        if endpoint in ("teams", "managers"):
            rows = [{"team_id": "H"}, {"team_id": "A"}]
        elif endpoint == "games":
            rows = games if q["season_name"] == "2026" else []
        else:
            local = lambda g: date.fromisoformat(g["date_time_utc"][:10]) - timedelta(days=1)
            rows = []
            for g in games:
                if g["status"] != "FullTime" or not q["start_date"] <= local(g) <= q["end_date"]:
                    continue
                v = float(g["last_updated_utc"]) + 0.1234
                if endpoint == "games/xgoals":
                    rows.append({"game_id": g["game_id"], "home_team_xgoals": v, "away_team_xgoals": 1.0})
                elif endpoint == "players/goals-added":
                    rows += [{"player_id": f"p{k}", "game_id": g["game_id"], "team_id": t,
                              "data": [{"action_type": "Passing", "goals_added_raw": v},
                                       {"action_type": "Shooting", "goals_added_raw": 0.5}]}
                             for t in "AH" for k in range(15)]
                else:
                    rows += [{"team_id": t, "game_id": g["game_id"], "xgoals_for": v} for t in "AH"]
        start = int(q.get("offset", 0))
        r = mock.Mock(status_code=200)
        r.json.return_value = rows[start:start + F.PAGE]
        return r

    with tempfile.TemporaryDirectory() as tmp:
        raw, ext = Path(tmp) / "raw", Path(tmp) / "ext"
        ext.mkdir()
        files = lambda: {f.name: f.read_text() for f in sorted((raw / "2026").glob("*.csv"))}
        stats_calls = lambda: [(e, q) for e, q in calls if "/" in e]

        def update():
            calls.clear()
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                run.cmd_fetch(argparse.Namespace(seasons=["2026"], full=False))
            return out.getvalue()

        with mock.patch.object(F.requests, "get", get), mock.patch.object(F.time, "sleep"), \
                mock.patch.object(F, "DATA_DIR", raw), mock.patch.object(run, "DATA_DIR", raw), \
                mock.patch.object(EXT, "EXT_DIR", ext):
            # a first download: everything, a few weeks at a time
            update()
            assert set(files()) == {"games.csv", *(f"{n}.csv" for n in F.STATS)}
            assert all((q["end_date"] - q["start_date"]).days <= F.SPAN_DAYS + 1 for _, q in stats_calls())
            gp = pd.read_csv(raw / "2026" / "team_gplus.csv")
            assert len(gp) == 80 and np.allclose(gp.gplus_buildup, 15 * 1.1234)

            # nothing new: one look at the games list, and not a byte changes
            before = files()
            update()
            assert not stats_calls() and files() == before

            # a new match, a match ASA has corrected and one still to be played
            games[:0] = [game(41, date(2026, 7, 9), status="PreMatch"), game(40, date(2026, 7, 2))]
            games[-6] = {**games[-6], "last_updated_utc": "2"}      # g5, in March
            update()
            asked = {(q["start_date"], q["end_date"]) for _, q in stats_calls()}
            assert asked == {(date(2026, 3, 15), date(2026, 3, 17)), (date(2026, 7, 1), date(2026, 7, 3))}
            after = files()
            for name in F.STATS:
                old, new = before[f"{name}.csv"].splitlines(), after[f"{name}.csv"].splitlines()
                assert [x for x in new if "g5," not in x and "g40," not in x] == \
                       [x for x in old if "g5," not in x], name
                assert any("g40," in x for x in new) and all("2.1234" in x or "31.851" in x for x in new if "g5," in x)

            # a match missing from one file is downloaded again
            path = raw / "2026" / "team_xpass.csv"
            path.write_text("".join(x for x in path.read_text().splitlines(True) if "g7," not in x))
            update()
            assert files() == after and len(stats_calls()) == len(F.STATS)

            # the source stops answering half-way: nothing is written, and the run carries on
            games.insert(1, game(42, date(2026, 7, 5)))
            down.add("players/goals-added")
            assert "::warning" in update() and files() == after

            # ... but the check fails once a match that finished days ago is missing
            side = lambda t: {"id": t}
            event = {"date": "2026-07-05T01:30Z", "status": "STATUS_FULL_TIME", "home": side("1"), "away": side("2")}
            (ext / "espn_standings.json").write_text(json.dumps([side("1"), side("2")]))
            (ext / "espn_events.json").write_text(json.dumps({"events": {"e": event}}))
            at = lambda d: datetime(2026, 7, d, 12, tzinfo=timezone.utc)
            assert not F.behind(at(8)) and F.behind(at(12))
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    run.cmd_check(None)
            except SystemExit as e:
                assert e.code == 1
            else:
                raise AssertionError("matches missing for days must fail the check")

            # back up: the match that was missed is there on the next run
            down.clear()
            update()
            assert not F.behind(at(12)) and all("g42," in x for x in files().values())
            # a match that is listed without its numbers is not in the history yet
            path.write_text("".join(x for x in path.read_text().splitlines(True) if "g42," not in x))
            assert F.behind(at(12))
            update()
            # a full download gives the same files as the small ones did
            small = files()
            with contextlib.redirect_stdout(io.StringIO()):
                run.cmd_fetch(argparse.Namespace(seasons=["2026"], full=True))
            assert files() == small
    print("match history downloads ok")


def main():
    test_playoff_formulas()
    test_workflows()
    test_fetch()
    test_table_matches()
    test_venue_city()
    test_watch()
    test_market()
    test_breakdown()
    test_seasons()
    test_bracket_resolution()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        teams = make_data(root)
        m = load_all(range(2013, 2027), root)
        assert m["season"].iloc[0] == "2013" and m["season"].iloc[-1] == "2026"
        assert len(m) > 5000 and m["home_xg_even"].notna().mean() > 0.9
        p0 = Params()
        P = bt.predict(m, p0)
        assert np.allclose(P.sum(1), 1) and (P >= 0).all()

        p = bt.fit(m, [str(y) for y in range(2013, 2023)], p0=Params(home=0.1, k=0.02, w_press=0.0), maxiter=250)
        print("fitted:", {k: round(v, 3) for k, v in p.to_dict().items()})
        test = [str(y) for y in range(2023, 2027)]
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
        cur = m[m.season == "2026"]
        conf_of = {t: ("East" if i % 2 else "West") for i, t in enumerate(teams)}
        cfg = L.load_config()
        lam = lambda h, a: st.lambdas(h, a, p)
        done, left = cur[cur.played], cur[~cur.played]
        base = L.table_from_results(list(zip(done.home_id, done.away_id, done.hg.astype(int), done.ag.astype(int))),
                                    teams, cfg)
        for start, spots in (("2026-01-01", 9), ("2027-01-01", 8)):
            fmt = L.format_for(start, cfg)
            sim = L.simulate_season(teams, conf_of, ["East", "West"], base, list(zip(left.home_id, left.away_id)),
                                    lam, p.rho, fmt, cfg, n=4000)
            tot = lambda k: sum(v[k] for v in sim.values())
            assert abs(tot("Champion") - 1) < 1e-9 and abs(tot("shield") - 1) < 1e-9
            assert abs(tot("Playoffs") - 2 * spots) < 1e-9 and abs(tot(fmt.final.key) - 2) < 1e-9
            pts_now = {t: base[t]["pts"] for t in teams}
            assert all(sim[t]["proj_pts"] >= pts_now[t] for t in teams)
            print(fmt.id, {t: round(v["Champion"], 3) for t, v in sorted(sim.items(), key=lambda x: -x[1]["Champion"])[:4]})

        # a decided Wild Card: the 8 seed never reaches Round One, the 9 seed always does
        fmt = L.format_for("2026-01-01", cfg)
        M = L.Matchups(teams, lam, p.rho)
        east = [t for t in teams if conf_of[t] == "East"][:9]
        west = [t for t in teams if conf_of[t] == "West"][:9]
        n = 4000
        seeds = {c: np.tile(np.array([M.idx[t] for t in lst]), (n, 1)) for c, lst in (("East", east), ("West", west))}
        strength = np.tile(np.arange(len(teams), dtype=float)[::-1], (n, 1))
        counts = L.simulate_playoffs(fmt, ["East", "West"], seeds, strength, M, np.random.default_rng(3),
                                     decided={"E-WC-1": M.idx[east[8]]})
        assert counts["R1"][M.idx[east[7]]] == 0 and counts["R1"][M.idx[east[8]]] == n
        assert counts["Champion"].sum() == n
        print("all checks passed")


if __name__ == "__main__":
    main()
