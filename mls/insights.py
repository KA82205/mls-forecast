"""Plain-language match notes computed from the match history.

Every note is a fact that can be recomputed from data/raw (MLS regular season
and playoffs since 2013). A match settled on penalties counts as a draw.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

NUM = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"]


def num(n: int) -> str:
    return NUM[n] if 0 <= n < len(NUM) else str(n)


def team_log(m: pd.DataFrame, tid: str) -> pd.DataFrame:
    """One row per played match for a team, oldest first."""
    g = m[m["played"] & ((m["home_id"] == tid) | (m["away_id"] == tid))].sort_values("date")
    home = g["home_id"] == tid
    out = pd.DataFrame({
        "game_id": g["game_id"], "date": g["date"], "season": g["season"],
        "knockout": g["knockout"],
        "ha": home.map({True: "H", False: "A"}),
        "opp": g["away_id"].where(home, g["home_id"]),
        "gf": g["hg"].where(home, g["ag"]).astype(int),
        "ga": g["ag"].where(home, g["hg"]).astype(int),
        "xgf": g["home_xg"].where(home, g["away_xg"]),
        "xga": g["away_xg"].where(home, g["home_xg"]),
        "pf": g["hp"].where(home, g["ap"]) if "hp" in g else np.nan,
        "pa": g["ap"].where(home, g["hp"]) if "hp" in g else np.nan,
    })
    out["res"] = "D"
    out.loc[out.gf > out.ga, "res"] = "W"
    out.loc[out.gf < out.ga, "res"] = "L"
    return out.reset_index(drop=True)


def streak(rows: pd.DataFrame, cond) -> int:
    """Length of the current run (most recent matches backwards) where cond holds."""
    n = 0
    for r in rows.iloc[::-1].itertuples(index=False):
        if not cond(r):
            break
        n += 1
    return n


def record(rows: pd.DataFrame) -> dict:
    return {"p": int(len(rows)), "w": int((rows.res == "W").sum()), "d": int((rows.res == "D").sum()),
            "l": int((rows.res == "L").sum()), "gf": int(rows.gf.sum()), "ga": int(rows.ga.sum())}


def form(rows: pd.DataFrame, names: dict, k: int = 5) -> list[dict]:
    """Last k matches, most recent first."""
    out = []
    for r in rows.tail(k).iloc[::-1].itertuples(index=False):
        f = {"date": r.date.tz_convert("America/New_York").strftime("%Y-%m-%d"), "res": r.res, "ha": r.ha,
             "opp": names.get(r.opp, r.opp), "gf": int(r.gf), "ga": int(r.ga)}
        if pd.notna(getattr(r, "pf", np.nan)) and pd.notna(getattr(r, "pa", np.nan)):
            f["pens"] = [int(r.pf), int(r.pa)]   # shootout, from this team's side; the match itself is a draw
        out.append(f)
    return out


def match_insights(m: pd.DataFrame, home: str, away: str, names: dict, kickoff: pd.Timestamp,
                   leaders: dict | None = None, ranks: dict | None = None, limit: int = 4) -> list[dict]:
    """Notes for one fixture. names maps team id -> display name; leaders maps side -> rows."""
    H, A = team_log(m, home), team_log(m, away)
    hn, an = names.get(home, home), names.get(away, away)
    out: dict[str, list[tuple[float, str]]] = {"home": [], "away": []}

    def add(side: str, weight: float, text: str):
        out[side].append((weight, text))

    # head to head at this ground
    h2h = H[(H.opp == away) & (H.ha == "H")]
    if len(h2h) >= 3:
        s = streak(h2h, lambda r: r.ga > 0)
        if s >= 3:
            add("home", 6 + s, f"{hn} have conceded in {num(s)} straight home meetings with {an}")
        s = streak(h2h, lambda r: r.res != "L")
        if s >= 4:
            add("home", 6 + s, f"{hn} are unbeaten in their last {num(s)} home meetings with {an}")
        last = h2h.tail(5)
        aw = int((last.res == "L").sum())
        if aw >= 3:
            add("away", 7 + aw, f"{an} have won {num(aw)} of their last {num(len(last))} visits to {hn}")
        elif aw == 0 and len(last) >= 4:
            add("away", 7, f"{an} are without a win in their last {num(len(last))} visits to {hn}")

    for side, T, tn, on, venue in (("home", H, hn, an, "H"), ("away", A, an, hn, "A")):
        if T.empty:
            continue
        place = "home" if venue == "H" else "away"
        V = T[T.ha == venue]
        # venue streaks
        w = streak(V, lambda r: r.res == "W")
        if w >= 3:
            goals = int(V.tail(w).gf.sum())
            add(side, 8 + w, f"{tn} have won {num(w)} straight {place} matches, scoring {goals} goals")
        else:
            u = streak(V, lambda r: r.res != "L")
            if u >= 5:
                add(side, 5 + u * 0.5, f"{tn} are unbeaten in {num(u)} straight {place} matches")
            lo = streak(V, lambda r: r.res != "W")
            if lo >= 4:
                add(side, 5 + lo * 0.5, f"{tn} are winless in their last {num(lo)} {place} matches")
        sc = streak(V, lambda r: r.gf > 0)
        if sc >= 5:
            won = int((V.tail(sc).res == "W").sum())
            add(side, 4 + sc * 0.5, f"{tn} have scored in {num(sc)} straight {place} matches, winning {num(won)} of them")
        # recent form, all venues
        last5 = T.tail(5)
        if len(last5) == 5:
            w5, l5 = int((last5.res == "W").sum()), int((last5.res == "L").sum())
            cs = int((last5.ga == 0).sum())
            gf5 = int(last5.gf.sum())
            if w5 >= 4:
                tail = f", keeping {num(cs)} clean sheets" if cs >= 3 else ""
                what = "their last five matches" if w5 == 5 else f"{num(w5)} of their last five matches"
                add(side, 7 + w5, f"{tn} have won {what}{tail}")
            elif l5 >= 4:
                add(side, 7 + l5, f"{tn} have lost {num(l5)} of their last five matches")
            if gf5 >= 11:
                tail = f", keeping {num(cs)} clean sheets" if cs >= 3 and w5 < 4 else ""
                add(side, 6 + gf5 * 0.2, f"{tn} have scored {gf5} goals in their last five matches{tail}")
            elif cs >= 3 and w5 < 4:
                add(side, 6 + cs, f"{tn} have kept {num(cs)} clean sheets in their last five matches")
        last10 = T.tail(10).dropna(subset=["xgf", "xga"])
        if len(last10) >= 8:
            won_xg = int((last10.xgf > last10.xga).sum())
            if won_xg >= 7:
                add(side, 5 + won_xg * 0.4,
                    f"{tn} created the better chances (expected goals) in {num(won_xg)} of their last {num(len(last10))} matches")
            elif won_xg <= 3:
                add(side, 5 + (10 - won_xg) * 0.4,
                    f"{tn} were out-created on expected goals in {num(len(last10) - won_xg)} of their last {num(len(last10))} matches")
            over = float(last10.gf.sum() - last10.xgf.sum())
            if abs(over) >= 4:
                how = "more" if over > 0 else "fewer"
                add(side, 4.5 + abs(over) * 0.2,
                    f"{tn} have scored {abs(over):.1f} goals {how} than their chances were worth over their last {num(len(last10))}")
        # rest
        prev = T.iloc[-1]
        days = (kickoff.normalize() - prev.date.normalize()).days
        if 0 < days <= 4:
            verb = {"W": "beating", "D": "drawing with", "L": "losing to"}[prev.res]
            add(side, 6.5, f"{tn} play {num(days)} days after {verb} "
                           f"{names.get(prev.opp, 'their last opponent')} {prev.gf}-{prev.ga}")
        # season leader
        rows = (leaders or {}).get(side) or []
        top = next((r for r in rows if r.get("cat") == "goalsLeaders" and r.get("goals")), None)
        if top and top["goals"] >= 8:
            extra = f" and {top['assists']} assists" if top.get("assists") else ""
            add(side, 5 + top["goals"] * 0.15,
                f"{top['name']} has {top['goals']} goals{extra} for {tn} this season")
        # where the model ranks them
        if ranks and side in ranks:
            r = ranks[side]
            if r["net"] <= 5 or r["net"] >= 20:
                add(side, 3.5, f"The model ranks {tn} {ordinal(r['net'])} of {r['of']} teams")

    result = []
    for side in ("home", "away"):
        seen, picked = set(), []
        for weight, text in sorted(out[side], key=lambda x: -x[0]):
            key = text.split(" have ")[-1][:14]
            if key in seen:
                continue
            seen.add(key)
            picked.append({"side": side, "text": text})
            if len(picked) == limit:
                break
        result += picked
    return result


def ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"
