"""Where the Premier League model reads and writes."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "epl"
RAW = DATA / "raw"
EXT = DATA / "ext"
CONFIG = ROOT / "config" / "epl"
OUT = ROOT / "output" / "epl"
PAGE = ROOT / "docs" / "premier-league"
SITE = PAGE / "data"
LOCKED = DATA / "locked.json"
ARCHIVE = DATA / "history.json"
