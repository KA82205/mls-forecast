"""How well each club's crest shows on the site's dark panels.

The pages draw crests on near-black panels, using ESPN's version for dark backgrounds where there is
one. A few crests are still mostly dark there, such as a black or navy roundel with a thin coloured
rim. For each crest address this records, on the panel colour, with each part of the crest counted by
how opaque it is:

  lum     the crest's average brightness (relative luminance, 0 black to 1 white)
  shown   the share of the crest that stands out from the panel (contrast of 3:1 or more, the usual
          bar for graphics that need to be seen)

The site builders mark a club whose crest is dim by these measures (`dim`), and the pages then show
that club's usual crest, made for light backgrounds, on a small cream disc instead.

Results are kept by address in crests.json next to the other snapshots, so each crest is downloaded
and measured once.
"""
from __future__ import annotations

import io
import json
from pathlib import Path

import requests

PANEL = (0x1E, 0x1C, 0x21)          # --panel in docs/assets/site.css
SIZE = 64                            # crests are measured at this size, close to how they are drawn
SHOWN = 3.0                          # contrast with the panel for a part of the crest to count as seen
DIM_LUM = 0.15                       # a crest darker than this on average...
DIM_SHOWN = 0.40                     # ...or with less than this share standing out is dim
HEADERS = {"User-Agent": "mls-forecast (+https://github.com/KA82205/mls-forecast)"}


def _lin(c: float) -> float:
    c /= 255
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _lum(rgb) -> float:
    r, g, b = rgb
    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def measure(data: bytes) -> dict | None:
    """Brightness and the share standing out, for an image with transparency, on the panel colour."""
    from PIL import Image

    im = Image.open(io.BytesIO(data)).convert("RGBA")
    im.thumbnail((SIZE, SIZE), Image.LANCZOS)
    bg = _lum(PANEL)
    tot = shown = weight = 0.0
    for r, g, b, a in zip(*(band.tobytes() for band in im.split())):
        if a < 13:                   # under 5% opaque: background showing through
            continue
        w = a / 255
        # the colour as drawn: the crest blended over the panel
        mix = tuple(round(c * w + p * (1 - w)) for c, p in zip((r, g, b), PANEL))
        lum = _lum(mix)
        hi, lo = max(lum, bg), min(lum, bg)
        tot += w * lum
        shown += w * ((hi + 0.05) / (lo + 0.05) >= SHOWN)
        weight += w
    if not weight:
        return None
    return {"lum": round(tot / weight, 4), "shown": round(shown / weight, 4)}


def update(urls, path: Path) -> dict:
    """Measure every crest address not measured yet; returns {address: measures}."""
    try:
        cache = json.loads(path.read_text()) if path.exists() else {}
    except json.JSONDecodeError:
        cache = {}
    todo = sorted({u for u in urls if u} - set(cache))
    if todo:
        try:
            import PIL  # noqa: F401
        except ImportError:
            return cache
    for u in todo:
        try:
            r = requests.get(u, headers=HEADERS, timeout=30)
            if r.status_code != 200:
                continue
            m = measure(r.content)
        except Exception:
            continue
        if m:
            cache[u] = m
    if todo:
        path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(cache, indent=1, sort_keys=True) + "\n"
        if not path.exists() or path.read_text() != text:
            path.write_text(text)
    return cache


def dim(team: dict, cache: dict) -> bool:
    """Whether the crest the dark pages would draw for this club is dim on the panel."""
    if not team.get("logo"):
        return False
    m = cache.get(team.get("logo_dark") or team.get("logo"))
    return bool(m) and (m["lum"] < DIM_LUM or m["shown"] < DIM_SHOWN)
