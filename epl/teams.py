"""Club names: football-data.co.uk ("Man United", "Nott'm Forest") and ESPN
("Manchester United", "Nottingham Forest") written the same way, so the two
sources can be joined without a hand-kept list for every club.

A name is reduced to plain lower-case words, short forms are spelt out, and
words that only say "football club" are dropped. Two names match when they are
equal or one is the other with words added at the end ("Hull" and "Hull City").
The few clubs known by a nickname are in ALIASES.
"""
from __future__ import annotations

import re
import unicodedata

ALIASES = {
    "wolves": "wolverhampton wanderers",
    "spurs": "tottenham hotspur",
    "west brom": "west bromwich albion",
    "sheffield weds": "sheffield wednesday",
    "qpr": "queens park rangers",
    "middlesboro": "middlesbrough",
    "brighton": "brighton hove albion",
}
WORDS = {"man": "manchester", "utd": "united", "nottm": "nottingham", "nott m": "nottingham", "st": "saint"}
DROP = {"fc", "afc", "and"}


def norm(name: str) -> str:
    s = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode().lower()
    s = s.replace("'", " ").replace("&", " ")
    s = " ".join(re.sub(r"[^a-z0-9 ]", " ", s).split())
    s = re.sub(r"\bnott m\b", "nottm", s)
    s = " ".join(WORDS.get(t, t) for t in s.split())
    s = " ".join(t for t in s.split() if t not in DROP)
    return ALIASES.get(s, s)


def same(a: str, b: str) -> bool:
    x, y = norm(a).split(), norm(b).split()
    if not x or not y:
        return False
    short, long_ = (x, y) if len(x) <= len(y) else (y, x)
    return long_[:len(short)] == short


def link(names: list[str], others: list[str]) -> dict[str, str]:
    """names -> the matching name in `others` (exact matches first, then
    prefix matches; a name that matches two others is left out)."""
    out, taken = {}, set()
    byn = {norm(o): o for o in others}
    for n in names:
        if norm(n) in byn:
            out[n] = byn[norm(n)]
            taken.add(out[n])
    for n in names:
        if n in out:
            continue
        hits = [o for o in others if o not in taken and same(n, o)]
        if len(hits) == 1:
            out[n] = hits[0]
            taken.add(hits[0])
    return out
