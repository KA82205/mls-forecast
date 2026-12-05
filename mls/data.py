"""Assemble cached ASA files into one match table, one row per game.

Columns produced:
  game_id, date, season (text label, e.g. "2026" or "2027-28"), knockout,
  extra_time, played, minutes,
  home_id, away_id, hg, ag,
  hp, ap                           shootout kicks scored (playoff games decided on penalties)
  home_xg, away_xg                 all shots
  home_xg_even, away_xg_even       shots while the score was level
  home_gplus, away_gplus           team g+ from passing, dribbling, receiving
  home_vert, away_vert             average vertical pass distance (territory)
Any column the API did not return is filled with NaN, and the model falls
back to what is available.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from .fetch import DATA_DIR


def _read(path: Path) -> pd.DataFrame:
    if not path.exists() or path.stat().st_size <= 1:
        return pd.DataFrame()
    df = pd.read_csv(path)
    keys = [c for c in ("game_id", "team_id") if c in df]
    return df.drop_duplicates(subset=keys) if keys else df


def _team_side(df: pd.DataFrame, value_cols: dict[str, str]) -> pd.DataFrame:
    """Keep game_id, team_id and the requested columns (renamed); missing -> NaN."""
    if df.empty or "game_id" not in df or "team_id" not in df:
        return pd.DataFrame(columns=["game_id", "team_id", *value_cols.values()])
    out = df[["game_id", "team_id"]].copy()
    for src, dst in value_cols.items():
        out[dst] = df[src] if src in df else np.nan
    return out


def load_season(season: int | str, data_dir: Path = DATA_DIR) -> pd.DataFrame:
    d = data_dir / str(season)
    games = _read(d / "games.csv")
    if games.empty:
        return pd.DataFrame()

    m = pd.DataFrame({
        "game_id": games["game_id"],
        "date": pd.to_datetime(games["date_time_utc"].str.replace(" UTC", ""), utc=True),
        "season": str(season),
        "home_id": games["home_team_id"],
        "away_id": games["away_team_id"],
        "hg": games.get("home_score"),
        "ag": games.get("away_score"),
        "minutes": games.get("expanded_minutes", pd.Series(np.nan, index=games.index)),
        "hp": games.get("home_penalties", pd.Series(np.nan, index=games.index)),
        "ap": games.get("away_penalties", pd.Series(np.nan, index=games.index)),
    })
    ko = games.get("knockout_game", pd.Series(False, index=games.index)).fillna(False).astype(bool)
    if "stage_name" in games:
        ko |= ~games["stage_name"].fillna("Regular Season").str.contains("Regular", case=False)
    m["knockout"] = ko
    et = games.get("extra_time", pd.Series(False, index=games.index)).fillna(False).astype(bool)
    m["extra_time"] = et | (m["minutes"].fillna(95) > 112)
    status = games.get("status")
    m["played"] = (status.eq("FullTime") if status is not None else m["hg"].notna()) & m["hg"].notna()

    # Game-level xG (always present for played games).
    gx = _read(d / "game_xg.csv")
    if not gx.empty:
        gx = gx[["game_id", "home_team_xgoals", "away_team_xgoals"]].rename(
            columns={"home_team_xgoals": "home_xg", "away_team_xgoals": "away_xg"})
        m = m.merge(gx, on="game_id", how="left")
    else:
        m["home_xg"] = m["away_xg"] = np.nan

    # Team-game splits: level-score xG, buildup g+, pass verticality.
    sides = [
        (_team_side(_read(d / "team_xg_even.csv"), {"xgoals_for": "xg_even"}), ["xg_even"]),
        (_read(d / "team_gplus.csv"), ["gplus_buildup"]),
        (_team_side(_read(d / "team_xpass.csv"), {"avg_vertical_distance_for": "vert"}), ["vert"]),
    ]
    for frame, cols in sides:
        for side, key in (("home", "home_id"), ("away", "away_id")):
            names = {c: f"{side}_{c}" for c in cols}
            if frame.empty or not {"game_id", "team_id"} <= set(frame.columns):
                for c in names.values():
                    m[c] = np.nan
                continue
            f = frame[["game_id", "team_id", *cols]].rename(columns={"team_id": key, **names})
            m = m.merge(f, on=["game_id", key], how="left")
    m = m.rename(columns={"home_gplus_buildup": "home_gplus", "away_gplus_buildup": "away_gplus"})
    return m.sort_values("date").reset_index(drop=True)


def load_all(seasons=None, data_dir: Path = DATA_DIR) -> pd.DataFrame:
    """Every saved season (or the ones named), one row per game, in date order."""
    from .seasons import saved
    labels = saved(data_dir) if seasons is None else [str(s) for s in seasons]
    frames = [load_season(s, data_dir) for s in labels]
    frames = [f for f in frames if not f.empty]
    return pd.concat(frames, ignore_index=True).sort_values("date").reset_index(drop=True)


def team_names(data_dir: Path = DATA_DIR) -> dict[str, str]:
    t = _read(data_dir / "teams.csv")
    return dict(zip(t["team_id"], t["team_short_name"])) if not t.empty else {}
