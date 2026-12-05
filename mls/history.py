"""Forecast history: what the model said before each match, against what happened.

Two records, kept apart on purpose:

  published   forecasts this site showed before kickoff, frozen at kickoff and
              graded once the match is final. Kept for good in data/history.json,
              so a new season's schedule never wipes the record.
  replay      every match of the held-out seasons, predicted the way the model
              would have predicted it at the time: ratings built only from
              earlier matches, parameters fit only on the training seasons.
              The site never published these; they show how the method holds up.

Results are graded on the 90-minute outcome (a match that went to extra time
or penalties was level after 90), and playoff forecasts also on who advanced.
"""
from __future__ import annotations

import json
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from .backtest import predict
from .ratings import Params, walk

ROOT = Path(__file__).resolve().parent.parent
ARCHIVE = ROOT / "data" / "history.json"
EASTERN = ZoneInfo("America/New_York")


def _read(path: Path, default):
    try:
        return json.loads(path.read_text()) if path.exists() else default
    except json.JSONDecodeError:
        return default


def outcome90(hs, as_, extra_time: bool, pens) -> str | None:
    if hs is None or as_ is None:
        return None
    if extra_time or (pens and pens[0] is not None):
        return "D"
    return "H" if hs > as_ else "A" if hs < as_ else "D"


def update_archive(events: list[dict], locked: dict, abbr_of: dict, season: str, round_name: dict,
                   archive: Path = ARCHIVE) -> dict:
    """Add every finished match that had a pre-match forecast. Records are never removed."""
    arc = _read(archive, {})
    changed = False
    for e in events:
        fc = locked.get(e["id"])
        if not fc or e["state"] != "post" or e["home"]["score"] is None:
            continue
        hs, as_ = e["home"]["score"], e["away"]["score"]
        pens = [e["home"]["pens"], e["away"]["pens"]]
        went_et = (e.get("period") or 0) >= 3 or "AET" in (e.get("status") or "")
        has_pens = pens[0] is not None
        home, away = abbr_of.get(e["home"]["id"], e["home"]["abbr"]), abbr_of.get(e["away"]["id"], e["away"]["abbr"])
        rec = {
            "id": e["id"], "date": pd.Timestamp(e["date"]).tz_convert(EASTERN).strftime("%Y-%m-%d"),
            "season": season, "round": round_name.get(e["id"], "Regular season"),
            "knockout": bool(fc.get("knockout")), "home": home, "away": away,
            "p": [fc["home_win"], fc["draw"], fc["away_win"]], "xg": [fc["home_xg"], fc["away_xg"]],
            "adv": [fc["home_advance"], fc["away_advance"]] if fc.get("knockout") else None,
            "made": fc.get("made"), "score": [hs, as_], "pens": pens if has_pens else None,
            "et": bool(went_et), "res": outcome90(hs, as_, went_et, pens if has_pens else None),
            "winner": home if e["home"]["winner"] else away if e["away"]["winner"] else None,
        }
        if arc.get(e["id"]) != rec:
            arc[e["id"]] = rec
            changed = True
    if changed:
        archive.write_text(json.dumps(arc, indent=1, sort_keys=True) + "\n")
    return arc


def replay(m: pd.DataFrame, p: Params, seasons: list[str], abbr: dict) -> list[list]:
    """Pre-match probabilities for every played match of `seasons`, from ratings
    that only know earlier matches. Compact rows:
    [date, home, away, p_home, p_draw, p_away, xg_home, xg_away, goals_home, goals_away, flags]
    flags: "k" playoff, "e" went past 90 minutes."""
    P = predict(m, p)
    _, lh, la = walk(m, p)
    rows = []
    mask = m["played"].to_numpy() & m["season"].isin(seasons).to_numpy()
    for i in np.flatnonzero(mask):
        r = m.iloc[i]
        et = bool(r.get("extra_time")) or (pd.notna(r.get("hp")) and pd.notna(r.get("ap")))
        flags = ("k" if r["knockout"] else "") + ("e" if et and r["knockout"] else "")
        rows.append([r["date"].tz_convert(EASTERN).strftime("%Y-%m-%d"),
                     abbr.get(r["home_id"], r["home_id"]), abbr.get(r["away_id"], r["away_id"]),
                     round(float(P[i, 0]), 3), round(float(P[i, 1]), 3), round(float(P[i, 2]), 3),
                     round(float(lh[i]), 2), round(float(la[i]), 2), int(r["hg"]), int(r["ag"]), flags])
    return rows


def base_rates(m: pd.DataFrame, seasons: list[str]) -> list[float]:
    """Home/draw/away frequencies in the training seasons: the no-skill benchmark."""
    g = m[m["played"] & m["season"].isin(seasons) & ~m["knockout"]]
    n = len(g) or 1
    return [round(float((g.hg > g.ag).sum() / n), 4), round(float((g.hg == g.ag).sum() / n), 4),
            round(float((g.hg < g.ag).sum() / n), 4)]
