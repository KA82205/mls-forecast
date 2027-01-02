"""Match history from football-data.co.uk, one CSV per season and division.

  E0   Premier League: results, shots, shots on target, corners, cards, and
       bookmakers' odds (used only to compare the model with the market)
  E1   Championship: results, used to rate newly promoted clubs

Files are saved under data/epl/raw/<division>/<season>.csv with only the columns
the model uses, in one fixed layout. Seasons are labelled "2025-26"; the site's
own code for that season is "2526".

The files are free to use (football-data.co.uk). The current season's file is
updated by the site a couple of times a week; matches it has not reached yet are
filled from ESPN's match stats (see epl/stats.py).
"""
from __future__ import annotations

import csv
import io
import time
from datetime import date
from pathlib import Path

import requests

from .paths import RAW

BASE = "https://www.football-data.co.uk/mmz4281/{code}/{div}.csv"
HEADERS = {"User-Agent": "mls-forecast (+https://github.com/KA82205/mls-forecast)"}
FIRST = {"E0": "2000-01", "E1": "1999-00"}     # shots are recorded from 2000-01

# Columns kept, in this order. Missing ones are left blank.
KEEP = {
    "E0": ["Date", "Time", "HomeTeam", "AwayTeam", "FTHG", "FTAG", "HTHG", "HTAG", "Referee",
           "HS", "AS", "HST", "AST", "HC", "AC", "HF", "AF", "HY", "AY", "HR", "AR",
           "PSH", "PSD", "PSA", "PSCH", "PSCD", "PSCA", "B365H", "B365D", "B365A",
           "B365CH", "B365CD", "B365CA", "AvgH", "AvgD", "AvgA", "AvgCH", "AvgCD", "AvgCA",
           "BbAvH", "BbAvD", "BbAvA"],
    "E1": ["Date", "Time", "HomeTeam", "AwayTeam", "FTHG", "FTAG", "HS", "AS", "HST", "AST"],
}
ALIASES = {"HG": "FTHG", "AG": "FTAG", "Home": "HomeTeam", "Away": "AwayTeam", "HT": "HomeTeam", "AT": "AwayTeam"}


def label(start_year: int) -> str:
    return f"{start_year}-{str(start_year + 1)[2:]}"


def start_year(lbl: str) -> int:
    return int(lbl[:4])


def code(lbl: str) -> str:
    """'2025-26' -> '2526'."""
    y = start_year(lbl)
    return f"{str(y)[2:]}{str(y + 1)[2:]}"


def season_of(day: date) -> str:
    """The season in progress (or about to start) on a date: a new one from July."""
    return label(day.year if day.month >= 7 else day.year - 1)


def seasons_between(first: str, last: str) -> list[str]:
    return [label(y) for y in range(start_year(first), start_year(last) + 1)]


def path(div: str, lbl: str) -> Path:
    return RAW / div / f"{lbl}.csv"


def saved(div: str = "E0") -> list[str]:
    d = RAW / div
    if not d.exists():
        return []
    return sorted(p.stem for p in d.glob("*.csv") if p.stat().st_size > 0)


def parse(text: str, div: str) -> list[dict]:
    """Rows of a football-data CSV, tolerant of the old files' quirks: a byte-order
    mark, blank trailing rows, rows longer or shorter than the header."""
    reader = csv.reader(io.StringIO(text.lstrip("﻿")))
    try:
        header = [h.strip() for h in next(reader)]
    except StopIteration:
        return []
    header = [ALIASES.get(h, h) for h in header]
    rows = []
    for raw in reader:
        if not raw or not any(c.strip() for c in raw):
            continue
        rec = {h: (raw[i].strip() if i < len(raw) else "") for i, h in enumerate(header) if h}
        if not rec.get("HomeTeam") or not rec.get("AwayTeam") or not rec.get("Date"):
            continue
        rows.append({k: rec.get(k, "") for k in KEEP[div]})
    return rows


def download(div: str, lbl: str) -> list[dict] | None:
    """One season's rows, or None if the file is not there (yet)."""
    url = BASE.format(code=code(lbl), div=div)
    for attempt in range(4):
        try:
            r = requests.get(url, headers=HEADERS, timeout=60)
            if r.status_code == 404:
                return None
            r.raise_for_status()
            try:
                text = r.content.decode("utf-8")
            except UnicodeDecodeError:
                text = r.content.decode("latin-1")
            return parse(text, div)
        except requests.RequestException:
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)
    return None


def write(div: str, lbl: str, rows: list[dict]) -> bool:
    """Save a season; returns True if the file changed. An empty download never
    replaces rows already saved."""
    p = path(div, lbl)
    if not rows:
        return False
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=KEEP[div], lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    text = buf.getvalue()
    if p.exists() and p.read_text() == text:
        return False
    if p.exists() and len(rows) < sum(1 for _ in p.open()) - 1:
        print(f"  {div} {lbl}: the download has fewer rows than the saved file; keeping the saved one")
        return False
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return True


def fetch(tokens: list[str], today: date | None = None) -> None:
    """'all' = every season from the first with shots; 'current' = the season in
    progress (the whole history too on a first run); or labels like 2019-20."""
    today = today or date.today()
    now = season_of(today)
    want: list[tuple[str, str]] = []
    for tok in tokens:
        if tok == "all" or (tok == "current" and not saved("E0")):
            for div in ("E0", "E1"):
                want += [(div, s) for s in seasons_between(FIRST[div], now)]
        elif tok == "current":
            want += [("E0", now), ("E1", now)]
            prev = label(start_year(now) - 1)
            for div in ("E0", "E1"):    # last season's final rows, if they arrived late
                if prev not in saved(div):
                    want.append((div, prev))
        else:
            want += [("E0", tok), ("E1", tok)]
    for div, s in dict.fromkeys(want):
        try:
            rows = download(div, s)
        except requests.RequestException as e:
            if not path(div, s).exists():
                raise
            # ESPN's match stats cover recent matches, so the saved file will do for now
            print(f"::warning title=Match history::football-data.co.uk did not answer for {div} {s} "
                  f"({type(e).__name__}). Keeping the saved file; the next run tries again.")
            continue
        if rows is None:
            print(f"  {div} {s}: not published")
            continue
        changed = write(div, s, rows)
        print(f"  {div} {s}: {len(rows)} matches{' (saved)' if changed else ''}", flush=True)
        time.sleep(0.5)
