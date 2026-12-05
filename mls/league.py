"""League rules (from config/league.json), standings, the playoff bracket and
the season simulator.

Nothing here assumes a season, a number of teams or a playoff format: the
format is read from the config and the bracket is built from its rounds.
A round's pairs name either a seed (an integer) or the winner of an earlier
tie ("R1.2" = winner of the second Round One tie in the same conference).
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path

import numpy as np

from .dixon_coles import score_matrix
from .playoffs import best_of_three_from, match_advance

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config" / "league.json"


# --------------------------------------------------------------------- config

@dataclass
class Round:
    key: str
    name: str
    plural: str = ""
    short: str = ""
    best_of: int = 1
    tie: str = "extra_time"          # "extra_time" (then penalties) or "penalties"
    pairs: list = field(default_factory=list)
    host: str = ""                   # overrides the format's hosting rule (the final)

    @property
    def extra_time(self) -> bool:
        return self.tie == "extra_time"


@dataclass
class Format:
    id: str
    name: str
    per_conference: int
    host: str                        # "seed" (better seed hosts) or "points" (better record hosts)
    rounds: list[Round]
    final: Round
    provisional: bool = False

    def round(self, key: str) -> Round | None:
        if key == self.final.key:
            return self.final
        return next((r for r in self.rounds if r.key == key), None)

    def to_json(self) -> dict:
        d = asdict(self)
        d.pop("final")
        d["final"] = asdict(self.final)
        return d


def load_config(path: Path = CONFIG) -> dict:
    return json.loads(path.read_text())


def _round(d: dict) -> Round:
    return Round(key=d["key"], name=d["name"], plural=d.get("plural") or d["name"],
                 short=d.get("short") or d["name"], best_of=int(d.get("best_of", 1)),
                 tie=d.get("tie", "extra_time"), pairs=d.get("pairs", []), host=d.get("host", ""))


def format_for(start: date | str | None, cfg: dict | None = None) -> Format:
    """The playoff format for a season that starts on `start`."""
    cfg = cfg or load_config()
    fid = cfg["default_format"]
    if start:
        s = str(start)[:10]
        for rule in cfg.get("formats_by_date", []):
            if rule["from"] <= s <= rule["to"]:
                fid = rule["format"]
    f = cfg["playoff_formats"][fid]
    return Format(id=fid, name=f.get("name", "Playoffs"), per_conference=int(f["per_conference"]),
                  host=f.get("host", "seed"), rounds=[_round(r) for r in f["rounds"]],
                  final=_round(f["final"]), provisional=bool(f.get("provisional")))


def parse_ref(ref):
    """1 -> ("seed", 1); "R1.2" -> ("win", "R1", 1)  (zero-based tie index)."""
    if isinstance(ref, int) or str(ref).isdigit():
        return ("seed", int(ref))
    key, n = str(ref).rsplit(".", 1)
    return ("win", key, int(n) - 1)


def slot_key(conf: str, rnd: str, i: int) -> str:
    return f"{conf[:1]}-{rnd}-{i + 1}"


# ------------------------------------------------------------------ standings

STAT_FIELDS = ("played", "w", "d", "l", "gf", "ga", "pts")


def table_from_results(results: list[tuple[str, str, int, int]], teams, cfg: dict) -> dict[str, dict]:
    """Points table from (home, away, home goals, away goals) results."""
    win, draw = cfg["points"]["win"], cfg["points"]["draw"]
    t = {x: dict.fromkeys(STAT_FIELDS, 0) for x in teams}
    for h, a, hg, ag in results:
        for me, gf, ga in ((h, hg, ag), (a, ag, hg)):
            if me not in t:
                t[me] = dict.fromkeys(STAT_FIELDS, 0)
            r = t[me]
            r["played"] += 1
            r["gf"] += gf
            r["ga"] += ga
            if gf > ga:
                r["w"] += 1
                r["pts"] += win
            elif gf == ga:
                r["d"] += 1
                r["pts"] += draw
            else:
                r["l"] += 1
    for r in t.values():
        r["gd"] = r["gf"] - r["ga"]
    return t


def rank_key(pts, w, gd, gf, tiebreakers, noise=None):
    """One sortable number per team (higher is better) from the tiebreaker order.
    Works on scalars or arrays; `noise` in [0, 1) breaks complete ties at random."""
    fields = {"points": (pts, 0), "wins": (w, 0), "goal_diff": (gd, 500), "goals_for": (gf, 0)}
    key = 0.0
    for name in tiebreakers:
        v, shift = fields[name]
        key = key * 1000.0 + (np.asarray(v, float) + shift)
    return key + (0.0 if noise is None else noise)


def rank(table: dict[str, dict], teams, tiebreakers) -> list[str]:
    """Teams ordered best first by the tiebreakers (complete ties by name)."""
    return sorted(teams, key=lambda t: (-rank_key(table[t]["pts"], table[t]["w"], table[t]["gd"],
                                                   table[t]["gf"], tiebreakers), t))


# ------------------------------------------------------------------- matchups

class Matchups:
    """Every team-v-team probability the bracket needs, priced once.

    single[k][i, j]  chance team i, at home, wins a knockout game against j
                     (k = "penalties": level after 90 goes to penalties;
                      k = "extra_time": extra time first)
    """

    def __init__(self, ids: list[str], lambdas, rho: float):
        self.ids = ids
        self.idx = {t: i for i, t in enumerate(ids)}
        n = len(ids)
        self.single = {"penalties": np.full((n, n), 0.5), "extra_time": np.full((n, n), 0.5)}
        for i, h in enumerate(ids):
            for j, a in enumerate(ids):
                if i == j:
                    continue
                lh, la = lambdas(h, a)
                self.single["penalties"][i, j] = match_advance(lh, la, rho, extra_time=False)
                self.single["extra_time"][i, j] = match_advance(lh, la, rho, extra_time=True)

    def game(self, i, j, tie: str):
        return self.single[tie][i, j]

    def series(self, i, j, tie: str, wins=(0, 0)):
        """Best of three, i hosting games one and three; vectorised over i, j."""
        home = self.single[tie][i, j]
        away = 1 - self.single[tie][j, i]
        return best_of_three_from(home, away, wins)

    def advance(self, i, j, rnd: Round, wins=(0, 0)):
        if rnd.best_of == 3:
            return self.series(i, j, rnd.tie, wins)
        return self.game(i, j, rnd.tie)


# ------------------------------------------------------------- the simulation

def simulate_playoffs(fmt: Format, conferences: list[str], seeds: dict[str, np.ndarray], better: np.ndarray,
                      M: Matchups, rng: np.random.Generator, decided: dict | None = None,
                      series: dict | None = None) -> dict:
    """Play the bracket once per row of `seeds`.

    seeds[c]  (n, per_conference) team indices, best seed first
    better    (n, teams) record strength, used when the better record hosts
    decided   slot key -> team index already through
    series    slot key -> (first team index, second team index, (wins, wins)) under way
    Returns counts per team: reached[round key], plus "Playoffs" and "Champion".
    """
    decided, series = decided or {}, series or {}
    n = next(iter(seeds.values())).shape[0]
    T = len(M.ids)
    rows = np.arange(n)
    seedno = np.full((n, T), 99, dtype=np.int16)
    counts = {"Playoffs": np.zeros(T)}
    for r in [*fmt.rounds, fmt.final]:
        counts[r.key] = np.zeros(T)
    counts["Champion"] = np.zeros(T)
    for c in conferences:
        s = seeds[c]
        for k in range(s.shape[1]):
            seedno[rows, s[:, k]] = k + 1
        np.add.at(counts["Playoffs"], s.ravel(), 1)

    def order(a, b, rule):
        """(first, second): first hosts, or is the higher seed of a series."""
        if rule == "points":
            first_a = better[rows, a] >= better[rows, b]
        else:
            first_a = seedno[rows, a] <= seedno[rows, b]
        return np.where(first_a, a, b), np.where(first_a, b, a)

    def play(key, rnd, a, b, rule):
        first, second = order(a, b, rule)
        np.add.at(counts[rnd.key], first, 1)
        np.add.at(counts[rnd.key], second, 1)
        if key in decided:
            return np.full(n, decided[key])
        p = M.advance(first, second, rnd)
        if key in series:
            f0, s0, w = series[key]
            hit = (first == f0) & (second == s0)
            if hit.any():
                p = np.where(hit, M.advance(np.array([f0]), np.array([s0]), rnd, w)[0], p)
        return np.where(rng.random(n) < p, first, second)

    champs = []
    for c in conferences:
        won: dict[tuple[str, int], np.ndarray] = {}
        for rnd in fmt.rounds:
            for i, (ra, rb) in enumerate(rnd.pairs):
                teams = []
                for ref in (ra, rb):
                    pr = parse_ref(ref)
                    teams.append(seeds[c][:, pr[1] - 1] if pr[0] == "seed" else won[(pr[1], pr[2])])
                won[(rnd.key, i)] = play(slot_key(c, rnd.key, i), rnd, teams[0], teams[1], rnd.host or fmt.host)
        last = fmt.rounds[-1]
        champs.append(won[(last.key, len(last.pairs) - 1)])
    if len(champs) == 2:
        champ = play(fmt.final.key, fmt.final, champs[0], champs[1], fmt.final.host or "points")
    else:
        champ = champs[0]
    np.add.at(counts["Champion"], champ, 1)
    return counts


def simulate_season(ids: list[str], conf_of: dict[str, str], conferences: list[str], base: dict[str, dict],
                    fixtures: list[tuple[str, str]], lambdas, rho: float, fmt: Format, cfg: dict,
                    n: int = 20000, seed: int = 11) -> dict[str, dict]:
    """Play out the rest of the regular season `n` times, seed the playoffs from
    each final table, then play the bracket. Ratings are held at today's values.
    """
    rng = np.random.default_rng(seed)
    T = len(ids)
    idx = {t: i for i, t in enumerate(ids)}
    win, draw = cfg["points"]["win"], cfg["points"]["draw"]
    col = lambda f: np.tile(np.array([base.get(t, {}).get(f, 0) for t in ids], float), (n, 1))
    pts, w, gf, ga = col("pts"), col("w"), col("gf"), col("ga")
    for h, a in fixtures:
        if h not in idx or a not in idx:
            continue
        lh, la = lambdas(h, a)
        P = score_matrix(lh, la, rho)
        cdf = P.ravel().cumsum()
        k = np.minimum(np.searchsorted(cdf, rng.random(n) * cdf[-1]), cdf.size - 1)
        hg, ag = np.divmod(k, P.shape[1])
        i, j = idx[h], idx[a]
        gf[:, i] += hg; ga[:, i] += ag; gf[:, j] += ag; ga[:, j] += hg
        hw, aw, dr = hg > ag, ag > hg, hg == ag
        pts[:, i] += win * hw + draw * dr
        pts[:, j] += win * aw + draw * dr
        w[:, i] += hw
        w[:, j] += aw
    key = rank_key(pts, w, gf - ga, gf, cfg["tiebreakers"], noise=rng.random((n, T)))
    shield = np.argmax(key, axis=1)
    seeds, first = {}, np.zeros(T)
    for c in conferences:
        members = np.array([idx[t] for t in ids if conf_of.get(t) == c])
        order = members[np.argsort(-key[:, members], axis=1)]
        seeds[c] = order[:, :fmt.per_conference]
        np.add.at(first, order[:, 0], 1)
    M = Matchups(ids, lambdas, rho)
    counts = simulate_playoffs(fmt, conferences, seeds, key, M, rng)
    sh = np.bincount(shield, minlength=T)
    out = {}
    for t, i in idx.items():
        out[t] = {"proj_pts": float(pts[:, i].mean()), "shield": sh[i] / n, "first": first[i] / n,
                  **{k: v[i] / n for k, v in counts.items()}}
    return out


# ------------------------------------------------------------ actual bracket

def resolve_bracket(fmt: Format, conferences: list[str], seeds: dict[str, list[str]], better: dict[str, float],
                    games: list[dict]) -> dict:
    """Every playoff slot, filled from the seeds and the results so far.

    games: playoff games, each {"id", "date", "state", "home", "away", "score": [h, a],
    "pens": [h, a], "winner": team or None}, team ids as in `seeds`.
    """
    games = sorted(games, key=lambda g: g["date"])
    seed_of = {t: i + 1 for c in conferences for i, t in enumerate(seeds.get(c, []))}

    def order(a, b, rule):
        if not (a and b):
            return a, b
        if rule == "points":
            first_a = better.get(a, 0) >= better.get(b, 0)
        else:
            first_a = seed_of.get(a, 99) <= seed_of.get(b, 99)
        return (a, b) if first_a else (b, a)

    def slot(conf, rnd, key, a, b, rule):
        a, b = order(a, b, rule)
        s = {"key": key, "round": rnd.key, "conference": conf, "teams": [a, b], "best_of": rnd.best_of,
             "games": [], "wins": [0, 0], "agg": [0, 0], "winner": None, "host": a}
        if not (a and b):
            return s
        for g in games:
            if {g["home"], g["away"]} != {a, b}:
                continue
            first_home = g["home"] == a
            sc = g["score"] if first_home else g["score"][::-1]
            pk = g["pens"] if first_home else g["pens"][::-1]
            s["games"].append({"id": g["id"], "date": g["date"], "state": g["state"], "home": g["home"],
                               "score": sc, "pens": pk})
            if g["state"] == "post":
                s["agg"][0] += sc[0] or 0
                s["agg"][1] += sc[1] or 0
                if g["winner"] == a:
                    s["wins"][0] += 1
                elif g["winner"] == b:
                    s["wins"][1] += 1
        need = rnd.best_of // 2 + 1
        s["winner"] = a if s["wins"][0] >= need else b if s["wins"][1] >= need else None
        if rnd.best_of == 1 and s["games"]:
            s["host"] = s["games"][-1]["home"]
        return s

    out: dict = {}
    champs = []
    for c in conferences:
        won: dict[tuple[str, int], str | None] = {}
        out[c] = {}
        for rnd in fmt.rounds:
            out[c][rnd.key] = []
            for i, (ra, rb) in enumerate(rnd.pairs):
                teams = []
                for ref in (ra, rb):
                    pr = parse_ref(ref)
                    lst = seeds.get(c, [])
                    teams.append((lst[pr[1] - 1] if pr[1] <= len(lst) else None) if pr[0] == "seed"
                                 else won.get((pr[1], pr[2])))
                s = slot(c, rnd, slot_key(c, rnd.key, i), teams[0], teams[1], rnd.host or fmt.host)
                s["from"] = [ra, rb]
                won[(rnd.key, i)] = s["winner"]
                out[c][rnd.key].append(s)
        last = fmt.rounds[-1]
        champs.append(won.get((last.key, len(last.pairs) - 1)))
    if len(champs) == 2:
        out["Final"] = slot("", fmt.final, fmt.final.key, champs[0], champs[1], fmt.final.host or "points")
        out["Final"]["from"] = conferences
    return out


def slots(bracket: dict, conferences: list[str]):
    """Every slot in play order."""
    for c in conferences:
        for lst in bracket.get(c, {}).values():
            yield from lst
    if "Final" in bracket:
        yield bracket["Final"]
