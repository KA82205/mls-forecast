"""Pull MLS data from the American Soccer Analysis public API and cache it as CSV.

Endpoints used (all under https://app.americansocceranalysis.com/api/v1/mls/):
  games                      one row per game: scores, teams, date, stage, status
  games/xgoals               one row per game: home/away goals and xG
  teams/xgoals               split_by_games, once for all shots and once for
                             level-score shots only (even_game_state)
  teams/xpass                split_by_games: passing volume, completion, verticality
  players/goals-added        split_by_games: g+ by action type, summed to teams
  teams                      id -> name lookup

Only what is new is downloaded. The games list is one quick request and says when each
game was last updated. Finished games that are not saved yet, or were updated since, are
then asked for, a few weeks at a time; every other saved row stays as it is. (A whole
season of goals added is slow for the API to put together: asking for it on every run
took nine minutes by the end of 2026, and then timed out.)
"""
from __future__ import annotations

import io
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests

BASE_URL = "https://app.americansocceranalysis.com/api/v1/mls/"
PAGE = 1000  # the API returns at most this many rows per request
TIMEOUT = 120           # seconds to wait for an answer
PAUSES = (5, 20, 60)    # seconds before each new try
SPAN_DAYS = 28          # the longest stretch of games asked for at once
LATE_DAYS = 4           # a finished match should be in the history by then
DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "raw"

# Action types that measure moving the ball toward goal (territory / pressure).
BUILDUP_ACTIONS = ("Passing", "Dribbling", "Receiving")

# The saved files of match numbers, and the request each one comes from.
STATS = {
    "game_xg": ("games/xgoals", {}),
    "team_xg": ("teams/xgoals", {"split_by_games": "true"}),
    "team_xg_even": ("teams/xgoals", {"split_by_games": "true", "even_game_state": "true"}),
    "team_xpass": ("teams/xpass", {"split_by_games": "true"}),
    "team_gplus": ("players/goals-added", {"split_by_games": "true"}),
}


def _get(endpoint: str, params: dict | None = None) -> pd.DataFrame:
    """GET an endpoint, following offset paging until a short page comes back."""
    params = {k: (",".join(map(str, v)) if isinstance(v, (list, tuple)) else v)
              for k, v in (params or {}).items()}
    rows, offset = [], 0
    while True:
        q = dict(params, offset=offset) if offset else params
        for pause in (*PAUSES, None):
            try:
                r = requests.get(BASE_URL + endpoint, params=q, timeout=TIMEOUT)
                r.raise_for_status()
                page = r.json()
                break
            except requests.RequestException:
                if pause is None:
                    raise
                time.sleep(pause)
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


def _saved(path: Path) -> pd.DataFrame:
    """A saved file as text, so that rows which are kept are written back unchanged."""
    if not path.exists() or path.stat().st_size <= 1:
        return pd.DataFrame(columns=["game_id"])
    return pd.read_csv(path, dtype=str, keep_default_na=False)


def up_to_date(games: pd.DataFrame, before: pd.DataFrame, stats: dict[str, pd.DataFrame]) -> pd.Series:
    """Which games need no download: they are in every saved file, and ASA has not
    updated them since the games list was saved (`before`)."""
    was = dict(zip(before["game_id"], before.get("last_updated_utc", [])))
    ok = games["game_id"].map(was) == games["last_updated_utc"]
    for saved in stats.values():
        ok &= games["game_id"].isin(saved["game_id"])
    return ok


def spans(days) -> list[tuple[date, date]]:
    """These days as date ranges of at most SPAN_DAYS, oldest first."""
    out: list[tuple[date, date]] = []
    for d in sorted(set(days)):
        if out and (d - out[-1][0]).days < SPAN_DAYS:
            out[-1] = (out[-1][0], d)
        else:
            out.append((d, d))
    return out


def download(games: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """The numbers of these games, one table for each saved file."""
    got = {name: [pd.DataFrame(columns=["game_id"])] for name in STATS}
    for first, last in spans(date.fromisoformat(d[:10]) for d in games["date_time_utc"]):
        # a day more on either side: an evening kickoff is the next day in UTC
        days = {"start_date": first - timedelta(days=1), "end_date": last + timedelta(days=1)}
        for name, (endpoint, options) in STATS.items():
            got[name].append(_get(endpoint, {**options, **days}))
    out = {}
    for name, parts in got.items():
        rows = pd.concat([p for p in parts if not p.empty] or parts, ignore_index=True)
        rows = rows[rows["game_id"].isin(games["game_id"])]
        if name == "team_gplus":
            rows = team_gplus_by_game(rows)
        out[name] = rows.drop_duplicates(subset=[c for c in ("game_id", "team_id") if c in rows])
    return out


def update_season(season: int | str, full: bool = False) -> bool:
    """Bring one season's files up to date, downloading only new and updated games (or
    every game, if `full`). False if ASA lists no games for the season.

    Nothing is written before everything has arrived, and the games list is written
    last, so a download that fails changes nothing and is simply tried again next time.
    """
    folder = DATA_DIR / str(season)
    games = _get("games", {"season_name": str(season)})
    if games.empty:
        return False
    stats = {name: _saved(folder / f"{name}.csv") for name in STATS}
    want = games[games["status"] == "FullTime"]
    if not full:
        want = want[~up_to_date(want, _saved(folder / "games.csv"), stats)]
    print(f"  {len(want)} of {len(games)} games to download", flush=True)
    new = download(want)
    if len(want):
        print("  received " + ", ".join(f"{name} {rows['game_id'].nunique()}" for name, rows in new.items()), flush=True)

    folder.mkdir(parents=True, exist_ok=True)
    for name, rows in new.items():
        if rows.empty:
            continue
        rows = pd.read_csv(io.StringIO(rows.to_csv(index=False)), dtype=str, keep_default_na=False)
        kept = stats[name][~stats[name]["game_id"].isin(rows["game_id"])]
        rows = pd.concat([kept, rows], ignore_index=True) if len(kept) else rows
        rows = games[["game_id"]].merge(rows, on="game_id")[rows.columns]       # newest first, like the games list
        if "team_id" in rows:
            rows = rows.sort_values(["game_id", "team_id"] if name == "team_gplus" else ["team_id", "game_id"])
        rows.to_csv(folder / f"{name}.csv", index=False)
    games.to_csv(folder / "games.csv", index=False)
    return True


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


def fetch_teams() -> pd.DataFrame:
    df = _get("teams")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    df.to_csv(DATA_DIR / "teams.csv", index=False)
    try:  # head coaches, for the match pages
        _get("managers").to_csv(DATA_DIR / "managers.csv", index=False)
    except Exception as e:  # not essential to the forecast
        print("managers not fetched:", e)
    return df


def has_games(season: str) -> bool:
    """Does ASA list any games under this season label? One quick request."""
    try:
        r = requests.get(BASE_URL + "games", params={"season_name": season}, timeout=60)
        return r.status_code == 200 and isinstance(r.json(), list) and len(r.json()) > 0
    except (requests.RequestException, ValueError):
        return False


def current_seasons(today, saved_labels: list[str]) -> list[str]:
    """Seasons worth refreshing now: whichever labels ASA uses for the season in
    progress (or about to start), plus the newest saved season in case its last
    results are still coming in."""
    from .seasons import candidates
    found = [s for s in candidates(today) if s in saved_labels or has_games(s)]
    if saved_labels and saved_labels[-1] not in found:
        found.append(saved_labels[-1])
    return sorted(set(found))


def behind(now: datetime | None = None) -> bool:
    """Is a league match that finished more than LATE_DAYS ago still missing?

    Compares the newest such match on ESPN's schedule with the newest one saved with all
    its numbers. Whatever the reason (ASA is down, has changed, or names the season in a
    way current_seasons does not try), the ratings have stopped following the season.
    """
    from . import ext
    from .seasons import saved
    cutoff = ((now or datetime.now(timezone.utc)) - timedelta(days=LATE_DAYS)).strftime("%Y-%m-%d")
    clubs = {s["id"] for s in ext.load("espn_standings.json", [])}      # leaves out the All-Star Game
    events = (ext.load("espn_events.json", {}).get("events") or {}).values()
    finished = [e["date"][:10] for e in events if e["status"].startswith(("STATUS_FULL", "STATUS_FINAL"))
                and {e["home"]["id"], e["away"]["id"]} <= clubs]
    have = [""]
    for label in saved(DATA_DIR)[-2:]:
        games = _saved(DATA_DIR / label / "games.csv")
        for name in STATS:
            games = games[games["game_id"].isin(_saved(DATA_DIR / label / f"{name}.csv")["game_id"])]
        have += list(games["date_time_utc"].str[:10])
    return max((d for d in finished if d < cutoff), default="") > max(have)
