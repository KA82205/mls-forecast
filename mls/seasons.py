"""Season labels.

A season is identified by the label the data source uses: "2026" for a
calendar-year season, "2027-28" (or similar) for one that spans two years.
Labels sort correctly as text ("2026" < "2027" < "2027-28" < "2028-29"), so
nothing here needs to know which kind of season comes next.
"""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path

LABEL = re.compile(r"^\d{4}(-\d{2}|-\d{4})?$")


def is_label(s: str) -> bool:
    return bool(LABEL.match(str(s)))


def saved(data_dir: Path) -> list[str]:
    """Seasons with a saved games file, oldest first."""
    if not data_dir.exists():
        return []
    out = [d.name for d in data_dir.iterdir()
           if d.is_dir() and is_label(d.name) and (d / "games.csv").exists()
           and (d / "games.csv").stat().st_size > 1]
    return sorted(out)


def candidates(today: date) -> list[str]:
    """Labels the season in progress (or about to start) could have on this date.

    Covers a calendar-year season ("2027") and a season spanning two years,
    written either way ("2027-28" or "2027-2028"), on both sides of the turn
    of the year.
    """
    y = today.year
    out = [str(y)]
    for a in (y - 1, y):
        out += [f"{a}-{str(a + 1)[2:]}", f"{a}-{a + 1}"]
    return out


def expand(tokens: list[str], saved_labels: list[str], today: date) -> list[str]:
    """Command-line season tokens -> labels.

    "2019" one season; "2013..2026" a range of calendar-year seasons;
    "all" every saved season; "current" whatever is in progress now
    (worked out by the caller from candidates()).
    """
    out: list[str] = []
    for tok in tokens:
        if tok == "all":
            out += saved_labels
        elif tok == "current":
            out += candidates(today)
        elif ".." in tok:
            lo, hi = tok.split("..")
            out += [str(y) for y in range(int(lo), int(hi) + 1)]
        else:
            out.append(tok)
    seen, uniq = set(), []
    for s in out:
        if s not in seen:
            seen.add(s)
            uniq.append(s)
    return uniq


def validation_split(labels: list[str], held_out: int = 4) -> tuple[list[str], list[str]]:
    """Train on everything but the most recent `held_out` seasons, test on those."""
    labels = sorted(labels)
    if len(labels) <= held_out + 1:
        return labels[:-1], labels[-1:]
    return labels[:-held_out], labels[-held_out:]
