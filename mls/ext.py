"""External snapshots: ESPN (schedule, results, lineups) and Kalshi (market prices).

Raw responses are trimmed of prose (headlines, articles, commentary text) and
saved under data/ext/, so the rest of the pipeline can build offline.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import requests

ESPN = "https://site.api.espn.com/apis/site/v2/sports/soccer/usa.1/"
ESPN_V2 = "https://site.api.espn.com/apis/v2/sports/soccer/usa.1/"
KALSHI = "https://api.elections.kalshi.com/trade-api/v2/"
EXT_DIR = Path(__file__).resolve().parent.parent / "data" / "ext"
HEADERS = {"User-Agent": "mls-forecast (+https://github.com/KA82205/mls-forecast)",
           "Accept": "application/json"}

# keys that hold prose, media or links rather than match facts
DROP = {"headlines", "news", "article", "videos", "commentary", "links", "broadcasts",
        "geoBroadcasts", "tickets", "ticketsInfo", "odds", "pickcenter", "againstTheSpread",
        "wallclockAvailable", "meta", "broadcast", "highlights", "playByPlaySource"}


def trim(x):
    if isinstance(x, dict):
        return {k: trim(v) for k, v in x.items() if k not in DROP}
    if isinstance(x, list):
        return [trim(v) for v in x]
    return x


def get(url: str, params: dict | None = None, origin: str | None = None):
    """GET JSON with retries. Returns (json or None, info dict)."""
    h = dict(HEADERS)
    if origin:
        h["Origin"] = origin
    info = {"url": url, "params": params}
    for attempt in range(3):
        try:
            r = requests.get(url, params=params, headers=h, timeout=30)
            info.update(status=r.status_code, cors=r.headers.get("access-control-allow-origin"),
                        bytes=len(r.content))
            if r.status_code == 200:
                return r.json(), info
            if r.status_code in (400, 401, 403, 404):
                info["body"] = r.text[:300]
                return None, info
        except Exception as e:  # network or JSON error
            info["error"] = repr(e)[:300]
        time.sleep(1.5 * (attempt + 1))
    return None, info


def save(name: str, obj) -> None:
    path = EXT_DIR / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=1, ensure_ascii=False))


def probe() -> None:
    """One-off look at what the feeds return."""
    log = []
    origin = "https://ka82205.github.io"
    sb, i = get(ESPN + "scoreboard", None, origin)
    log.append(i)
    days = [d[:10].replace("-", "") for d in (sb or {}).get("leagues", [{}])[0].get("calendar", [])
            if d[:10] >= "2026-11-18"]
    events = []
    for day in days:
        d, i = get(ESPN + "scoreboard", {"dates": day})
        i["events"] = len((d or {}).get("events", []))
        log.append(i)
        events += (d or {}).get("events", [])
    save("probe/playoff_scoreboard.json", trim({"days": days, "events": events}))
    done = [e for e in events if e["status"]["type"].get("completed")]
    todo = [e for e in events if not e["status"]["type"].get("completed")]
    for e in done[-3:] + todo[:1]:
        sm, i = get(ESPN + "summary", {"event": e["id"]}, origin)
        log.append(i)
        if sm:
            sample = {"top_keys": sorted(sm.keys())}
            for k in ("commentary", "keyEvents"):
                items = sm.get(k) or []
                sample[k + "_count"] = len(items)
                sample[k + "_sample"] = [
                    {kk: (vv if kk != "text" else f"<{len(str(vv))} chars>") for kk, vv in it.items()}
                    for it in items[:10]]
            save(f"probe/summary_{e['id']}_shape.json", sample)
            save(f"probe/summary_{e['id']}.json", trim(sm))
    if events:
        tid = events[-1]["competitions"][0]["competitors"][0]["team"]["id"]
        for path in (f"teams/{tid}/roster", f"teams/{tid}", f"teams/{tid}/schedule"):
            d, i = get(ESPN + path, None, origin)
            log.append(i)
            if d:
                save("probe/" + path.replace("/", "_") + ".json", trim(d))
    for t in ("KXMLSGAME", "KXMLSADVANCE", "KXMLSCUP", "KXMLSEAST", "KXMLSWEST", "KXMLSMOV"):
        ev, i = get(KALSHI + "events", {"series_ticker": t, "status": "open",
                                        "with_nested_markets": "true", "limit": 100})
        log.append(i)
        if ev is not None:
            save(f"probe/kalshi_events_{t}.json", ev)
    save("probe/_log.json", log)


if __name__ == "__main__":
    import traceback
    try:
        probe()
    except Exception:
        save("probe/_error.json", {"traceback": traceback.format_exc()})
