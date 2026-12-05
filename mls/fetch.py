"""Pull MLS data from the American Soccer Analysis public API and cache it as CSV.

Endpoints used (all under https://app.americansocceranalysis.com/api/v1/mls/):
  games                      one row per game: scores, teams, date, stage, status
  games/xgoals               one row per game: home/away goals and xG
  teams/xgoals               split_by_games, once for all shots and once for
                             level-score shots only (even_game_state)
  teams/xpass                split_by_games: passing volume, completion, verticality
  players/goals-added        split_by_games: g+ by action type, summed to teams
  teams                      id -> name lookup
"""
from __future__ import annotations

import time
from pathlib import Path

import pandas as pd
import requests

BASE_URL = "https://app.americansocceranalysis.com/api/v1/mls/"
PAGE = 1000  # the API returns at most this many rows per request
DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "raw"

# Action types that measure moving the ball toward goal (territory / pressure).
BUILDUP_ACTIONS = ("Passing", "Dribbling", "Receiving")


def _get(endpoint: str, params: dict | None = None) -> pd.DataFrame:
    """GET an endpoint, following offset paging until a short page comes back."""
    params = {k: (",".join(map(str, v)) if isinstance(v, (list, tuple)) else v)
              for k, v in (params or {}).items()}
    rows, offset = [], 0
    while True:
        q = dict(params, offset=offset) if offset else params
        for attempt in range(4):
            try:
                r = requests.get(BASE_URL + endpoint, params=q, timeout=60)
                r.raise_for_status()
                break
            except requests.RequestException:
                if attempt == 3:
                    raise
                time.sleep(2 ** attempt)
        page = r.json()
        if isinstance(page, dict):  # some endpoints return a single object
            page = [page]
        rows.extend(page)
        if len(page) < PAGE:
            break
        offset += PAGE
    df = pd.DataFrame(rows)
    # the API can return the same row on two pages; drop exact repeats
    hashable = [c for c in df.columns if not df[c].map(lambda v: isinstance(v, (list, dict))).any()]
    return df.drop_duplicates(subset=hashable or None).reset_index(drop=True)


def fetch_season(season: int | str) -> dict[str, pd.DataFrame]:
    s = str(season)
    out = {}
    out["games"] = _get("games", {"season_name": s})
    out["game_xg"] = _get("games/xgoals", {"season_name": s})
    out["team_xg"] = _get("teams/xgoals", {"season_name": s, "split_by_games": "true"})
    out["team_xg_even"] = _get("teams/xgoals", {"season_name": s, "split_by_games": "true",
                                                "even_game_state": "true"})
    out["team_xpass"] = _get("teams/xpass", {"season_name": s, "split_by_games": "true"})
    out["player_gplus"] = _get("players/goals-added", {"season_name": s, "split_by_games": "true"})
    return out


def team_gplus_by_game(player_gplus: pd.DataFrame) -> pd.DataFrame:
    """Sum player g+ to team-game level: buildup (pass/dribble/receive) and total."""
    if player_gplus.empty:
        return pd.DataFrame(columns=["game_id", "team_id", "gplus_buildup", "gplus_total"])
    player_gplus = player_gplus.drop_duplicates(subset=[c for c in ("player_id", "game_id", "team_id") if c in player_gplus])
    recs = []
    for row in player_gplus.itertuples(index=False):
        build = total = 0.0
        for a in row.data:
            total += a["goals_added_raw"]
            if a["action_type"] in BUILDUP_ACTIONS:
                build += a["goals_added_raw"]
        recs.append((row.game_id, row.team_id, build, total))
    df = pd.DataFrame(recs, columns=["game_id", "team_id", "gplus_buildup", "gplus_total"])
    return df.groupby(["game_id", "team_id"], as_index=False).sum()


def save_season(season: int | str, frames: dict[str, pd.DataFrame]) -> None:
    d = DATA_DIR / str(season)
    d.mkdir(parents=True, exist_ok=True)
    for name, df in frames.items():
        if name == "player_gplus":
            team_gplus_by_game(df).to_csv(d / "team_gplus.csv", index=False)
        else:
            df.to_csv(d / f"{name}.csv", index=False)


def fetch_teams() -> pd.DataFrame:
    df = _get("teams")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    df.to_csv(DATA_DIR / "teams.csv", index=False)
    try:  # head coaches, for the match pages
        _get("managers").to_csv(DATA_DIR / "managers.csv", index=False)
    except Exception as e:  # not essential to the forecast
        print("managers not fetched:", e)
    return df


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser(description="Download MLS seasons from ASA")
    p.add_argument("seasons", nargs="+", help="e.g. 2013 2014 ... or 2013-2026")
    a = p.parse_args()
    seasons: list[int] = []
    for tok in a.seasons:
        if "-" in tok:
            lo, hi = map(int, tok.split("-"))
            seasons += list(range(lo, hi + 1))
        else:
            seasons.append(int(tok))
    fetch_teams()
    for s in seasons:
        print(f"fetching {s} ...", flush=True)
        save_season(s, fetch_season(s))
