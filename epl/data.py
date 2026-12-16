"""The match table: one row per Premier League match, oldest first.

Columns:
  game_id, date (UTC), season ("2025-26"), home_id, away_id (football-data club names),
  hg, ag                 full-time goals
  hs, as_, hst, ast      shots and shots on target (on target includes goals)
  hc, ac                 corners
  hr, ar                 red cards
  played                 the result is in
  p_home, p_draw, p_away the bookmakers' closing probabilities, overround removed
                         (Pinnacle where available, else the market average, else
                         Bet365); only to compare the model with the market
  source                 "fd" (football-data.co.uk) or "espn" (a recent match the
                         football-data file has not reached yet)
"""
from __future__ import annotations

import json
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from . import fetch as F
from .paths import EXT

LONDON = ZoneInfo("Europe/London")
NUM = ["FTHG", "FTAG", "HS", "AS", "HST", "AST", "HC", "AC", "HR", "AR"]
ODDS = [("PSCH", "PSCD", "PSCA"), ("AvgCH", "AvgCD", "AvgCA"), ("PSH", "PSD", "PSA"),
        ("B365CH", "B365CD", "B365CA"), ("AvgH", "AvgD", "AvgA"), ("BbAvH", "BbAvD", "BbAvA"),
        ("B365H", "B365D", "B365A")]


def _dates(df: pd.DataFrame) -> pd.Series:
    """Kickoff in UTC from the UK date and time (3 pm when no time is given)."""
    d = pd.to_datetime(df["Date"], format="%d/%m/%Y", errors="coerce")
    short = d.isna()
    d[short] = pd.to_datetime(df.loc[short, "Date"], format="%d/%m/%y", errors="coerce")
    t = df["Time"].where(df["Time"].astype(str).str.match(r"^\d{1,2}:\d{2}$"), "15:00") \
        if "Time" in df else pd.Series("15:00", index=df.index)
    local = pd.to_datetime(d.dt.strftime("%Y-%m-%d") + " " + t.astype(str), errors="coerce")
    return local.dt.tz_localize(LONDON, ambiguous="NaT", nonexistent="shift_forward").dt.tz_convert("UTC")


def implied(df: pd.DataFrame) -> np.ndarray:
    """Closing home/draw/away probabilities, normalised; NaN where no odds."""
    out = np.full((len(df), 3), np.nan)
    for cols in ODDS:
        if not all(c in df for c in cols):
            continue
        o = df[list(cols)].apply(pd.to_numeric, errors="coerce").to_numpy(float)
        ok = np.isnan(out[:, 0]) & np.all(o > 1.0, axis=1)
        inv = 1.0 / o[ok]
        out[ok] = inv / inv.sum(axis=1, keepdims=True)
    return out


def load_season(lbl: str, div: str = "E0") -> pd.DataFrame:
    p = F.path(div, lbl)
    if not p.exists():
        return pd.DataFrame()
    df = pd.read_csv(p, dtype=str, keep_default_na=False)
    if df.empty:
        return pd.DataFrame()
    for c in NUM:
        df[c] = pd.to_numeric(df[c], errors="coerce") if c in df else np.nan
    m = pd.DataFrame({
        "date": _dates(df), "season": lbl,
        "home_id": df["HomeTeam"].str.strip(), "away_id": df["AwayTeam"].str.strip(),
        "hg": df["FTHG"], "ag": df["FTAG"], "hs": df["HS"], "as_": df["AS"], "hst": df["HST"], "ast": df["AST"],
        "hc": df["HC"], "ac": df["AC"], "hr": df["HR"], "ar": df["AR"],
    })
    if div == "E0":
        P = implied(df)
        m["p_home"], m["p_draw"], m["p_away"] = P[:, 0], P[:, 1], P[:, 2]
    m["played"] = m["hg"].notna() & m["ag"].notna()
    m["source"] = "fd"
    m["game_id"] = m["season"] + ":" + m["date"].dt.strftime("%Y-%m-%d") + ":" + m["home_id"] + ":" + m["away_id"]
    return m.dropna(subset=["date"]).sort_values("date").reset_index(drop=True)


def recent_from_espn(m: pd.DataFrame) -> pd.DataFrame:
    """Finished matches of the current season that the football-data file has not
    reached yet, from ESPN's match stats (data/epl/ext/espn_stats.json)."""
    p = EXT / "espn_stats.json"
    if not p.exists():
        return pd.DataFrame()
    try:
        rows = json.loads(p.read_text()).get("matches", {})
    except json.JSONDecodeError:
        return pd.DataFrame()
    if not rows:
        return pd.DataFrame()
    have = set(zip(m["date"].dt.strftime("%Y-%m-%d"), m["home_id"], m["away_id"]))
    have_pairs = set(zip(m["season"], m["home_id"], m["away_id"]))
    out = []
    for r in rows.values():
        if not r.get("fd_home") or not r.get("fd_away") or r.get("hg") is None:
            continue
        day = pd.Timestamp(r["date"]).tz_convert(LONDON).strftime("%Y-%m-%d")
        if (day, r["fd_home"], r["fd_away"]) in have or (r["season"], r["fd_home"], r["fd_away"]) in have_pairs:
            continue
        out.append({"date": pd.Timestamp(r["date"]), "season": r["season"], "home_id": r["fd_home"],
                    "away_id": r["fd_away"], "hg": r["hg"], "ag": r["ag"], "hs": r.get("hs"), "as_": r.get("as"),
                    "hst": r.get("hst"), "ast": r.get("ast"), "hc": r.get("hc"), "ac": r.get("ac"),
                    "hr": r.get("hr"), "ar": r.get("ar"), "p_home": np.nan, "p_draw": np.nan, "p_away": np.nan,
                    "played": True, "source": "espn", "game_id": f"espn:{r['id']}"})
    if not out:
        return pd.DataFrame()
    df = pd.DataFrame(out)
    for c in ("hs", "as_", "hst", "ast", "hc", "ac", "hr", "ar", "hg", "ag"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


def load_all(seasons=None, with_recent: bool = True) -> pd.DataFrame:
    labels = F.saved("E0") if seasons is None else list(seasons)
    frames = [f for f in (load_season(s) for s in labels) if not f.empty]
    m = pd.concat(frames, ignore_index=True)
    if with_recent:
        extra = recent_from_espn(m)
        if not extra.empty:
            m = pd.concat([m, extra], ignore_index=True)
    return m.sort_values(["date", "game_id"]).reset_index(drop=True)


def championship_gd(lbl: str) -> dict[str, float]:
    """Goal difference per game of every Championship club in a season (for promoted clubs)."""
    e1 = load_season(lbl, "E1")
    if e1.empty:
        return {}
    e1 = e1[e1["played"]]
    gd = {}
    n = {}
    for r in e1.itertuples(index=False):
        for t, d in ((r.home_id, r.hg - r.ag), (r.away_id, r.ag - r.hg)):
            gd[t] = gd.get(t, 0.0) + d
            n[t] = n.get(t, 0) + 1
    return {t: gd[t] / n[t] for t in gd if n[t] >= 10}
