"""One-off look at what the outside feeds carry for the Premier League.

Writes data/epl/probe.json: the shape of ESPN's match summaries (shot-by-shot
commentary, match stats, lineups) for a recent match and for older seasons, the
standings feed, how Polymarket names its Premier League markets, and whether
Understat answers. Used once while building the model; nothing reads it.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

import requests

from .paths import DATA

ESPN = "https://site.api.espn.com/apis/site/v2/sports/soccer/eng.1/"
ESPN_V2 = "https://site.api.espn.com/apis/v2/sports/soccer/eng.1/"
GAMMA = "https://gamma-api.polymarket.com/"
HEADERS = {"User-Agent": "mls-forecast (+https://github.com/KA82205/mls-forecast)", "Accept": "application/json"}
SHOT = re.compile(r"^(Attempt|Goal!|Penalty|Own Goal)", re.I)


def get(url, params=None):
    try:
        r = requests.get(url, params=params, headers=HEADERS, timeout=30)
        try:
            body = r.json()
        except ValueError:
            body = r.text[:300]
        return r.status_code, body
    except Exception as e:  # noqa: BLE001
        return None, str(e)[:200]


def summary_shape(eid: str) -> dict:
    code, sm = get(ESPN + "summary", {"event": eid})
    if not isinstance(sm, dict):
        return {"event": eid, "status": code, "error": str(sm)[:200]}
    com = sm.get("commentary") or []
    texts = [{"time": (c.get("time") or {}).get("displayValue"), "text": c.get("text"),
              "play": sorted((c.get("play") or {}).keys())} for c in com]
    shots = [t for t in texts if t["text"] and SHOT.match(t["text"])]
    ke = sm.get("keyEvents") or []
    box = {}
    for t in (sm.get("boxscore") or {}).get("teams") or []:
        box[(t.get("team") or {}).get("abbreviation")] = {s.get("name"): s.get("displayValue")
                                                          for s in t.get("statistics") or []}
    rosters = [{"formation": r.get("formation"), "players": len(r.get("roster") or [])} for r in sm.get("rosters") or []]
    first_play = (com[0].get("play") if com else None) or {}
    return {"event": eid, "status": code, "keys": sorted(sm.keys()), "commentary": len(com),
            "shots": len(shots), "shot_samples": shots[:12], "first_samples": texts[:4],
            "play_example": {k: first_play.get(k) for k in list(first_play)[:12]},
            "key_events": len(ke), "key_event_example": ke[:2] if ke else None,
            "boxscore": box, "rosters": rosters,
            "header_competitors": [{"abbr": (c.get("team") or {}).get("abbreviation"), "score": c.get("score")}
                                   for c in (((sm.get("header") or {}).get("competitions") or [{}])[0]
                                             .get("competitors") or [])]}


def first_final_event(day: str):
    code, sb = get(ESPN + "scoreboard", {"dates": day})
    if not isinstance(sb, dict):
        return None, code
    for e in sb.get("events") or []:
        if (e.get("status") or {}).get("type", {}).get("state") == "post":
            return e["id"], e.get("name")
    return None, f"no finished match on {day}"


def main() -> None:
    out = {"made": datetime.now(timezone.utc).isoformat(timespec="minutes"), "espn": {}, "polymarket": {}}
    for day in ("20261213", "20240504", "20190504", "20150502", "20100501", "20050507", "20010505"):
        eid, name = first_final_event(day)
        out["espn"][day] = {"name": name, **(summary_shape(eid) if eid else {})}
    code, st = get(ESPN_V2 + "standings")
    if isinstance(st, dict):
        groups = st.get("children") or [st]
        e0 = ((groups[0].get("standings") or {}).get("entries") or [{}])[0]
        out["standings"] = {"status": code, "groups": [g.get("name") for g in groups],
                            "entry_keys": sorted(e0.keys()),
                            "stats": {s.get("name"): s.get("value") for s in e0.get("stats") or []},
                            "note": e0.get("note")}
    code, sports = get(GAMMA + "sports")
    epl = [s for s in sports if isinstance(s, dict) and str(s.get("sport", "")).lower() in ("epl", "premier-league")] \
        if isinstance(sports, list) else []
    out["polymarket"]["sports"] = {"status": code, "epl": epl}
    series = (epl[0].get("series") if epl else None)
    for name, params in (("series_open", {"series_id": series, "closed": "false", "limit": 30}),
                         ("series_recent", {"series_id": series, "closed": "true", "limit": 30,
                                            "order": "startDate", "ascending": "false"}),
                         ("guess", {"slug": "epl-ars-bou-2026-12-13"}),
                         ("guess2", {"slug": "epl-cov-ast-2026-12-13"})):
        if params.get("series_id") is None and name.startswith("series"):
            continue
        code, ev = get(GAMMA + "events", params)
        out["polymarket"][name] = {"status": code, "slugs": [e.get("slug") for e in ev if isinstance(e, dict)][:30]
                                   if isinstance(ev, list) else str(ev)[:200]}
        if isinstance(ev, list) and ev and name in ("series_open", "guess", "guess2"):
            mk = ev[0].get("markets") or []
            out["polymarket"][name]["markets"] = [{"slug": m.get("slug"), "title": m.get("groupItemTitle"),
                                                   "outcomes": m.get("outcomes")} for m in mk[:6]]
    try:
        r = requests.get("https://understat.com/league/EPL", headers=HEADERS, timeout=30)
        out["understat"] = {"status": r.status_code, "start": re.sub(r"\s+", " ", r.text[:400])}
    except Exception as e:  # noqa: BLE001
        out["understat"] = {"error": str(e)[:200]}
    DATA.mkdir(parents=True, exist_ok=True)
    (DATA / "probe.json").write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n")
    print(json.dumps({k: (v if k != "espn" else {d: x.get("commentary") for d, x in v.items()})
                      for k, v in out.items() if k != "polymarket"}, indent=1)[:3000])


if __name__ == "__main__":
    main()
