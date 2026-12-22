"""Pick one safe parlay a day at +100 or longer and keep a graded history."""
import json, math, re, unicodedata, urllib.request
from datetime import datetime
from itertools import combinations
from pathlib import Path
from zoneinfo import ZoneInfo

# ---- the rules: edit these to change how picks are made ----
MIN_GAMES, MIN_L10 = 15, 0.80
PRIOR = 10          # how many "games" of weight the sportsbook's price gets
VIG = 0.95          # shave the price's implied chance to remove the book's cut
TARGET = 2.0        # decimal payout; 2.0 = +100
TIERS = (1.0, 0.95, 0.90)   # safe parlay: hit rates to try, strictest first
MIN_BUFFER = 1.0            # average must beat the line by this many standard deviations
STATS = {"PTS": "pts", "REB": "reb", "AST": "ast", "3PM": "tpm"}
INJURIES = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries"
STANDINGS = "https://site.api.espn.com/apis/v2/sports/basketball/nba/standings"
ROOT = Path(__file__).parent
OUT = ROOT / "data" / "safe.json"

def norm(s):
    return re.sub("[^a-z]", "", unicodedata.normalize("NFD", s).lower())

def injured():
    """Names listed out, doubtful or questionable; None if the feed fails."""
    try:
        with urllib.request.urlopen(INJURIES, timeout=30) as r:
            teams = json.load(r)["injuries"]
        return {norm(i["athlete"]["displayName"]) for t in teams for i in t["injuries"]
                if i["status"].lower() in ("out", "doubtful", "questionable")}
    except Exception as e:
        print("Injury feed unavailable:", e)
        return None

def bottom_teams():
    """Seeds 14 and 15 in each conference; None if the feed fails."""
    try:
        with urllib.request.urlopen(STANDINGS, timeout=30) as r:
            out = set()
            for conf in json.load(r)["children"]:
                rows = sorted(conf["standings"]["entries"], key=lambda e: next(
                    s["value"] for s in e["stats"] if s["name"] == "winPercent"))
                out |= {e["team"]["abbreviation"] for e in rows[:2]}
        return out if len(out) == 4 else None
    except Exception as e:
        print("Standings unavailable:", e)
        return None

def pick_safe(data, odds, today, skip):
    """Strictest hit rate that can reach +100, then fewest legs (4 to 7)."""
    col = data["cols"].index
    players = {norm(p["name"]): p for p in data["players"]}
    legs, bottom = [], bottom_teams()
    for name, o in odds["players"].items():
        p = players.get(norm(name))
        if not p or o["date"] != today or norm(name) in skip or p["team"] in (bottom or ()):
            continue
        for stat, line, price in o["legs"]:
            v = [r[col(STATS[stat])] for r in p["g"]]
            n = len(v)
            if n < MIN_GAMES:
                continue
            avg = sum(v) / n
            sd = math.sqrt(sum((x - avg) ** 2 for x in v) / n)
            z = (avg - line) / (sd or 1)          # buffer, comparable across stats
            hit = sum(x >= line for x in v)
            last = v and [r[col(STATS[stat])] >= line for r in p["g"][:10]]
            if z < MIN_BUFFER or hit / n < TIERS[-1] or sum(last) / len(last) < MIN_L10:
                continue
            dec = 1 + (100 / -price if price < 0 else price / 100)
            legs.append({"player": name, "stat": stat, "line": line, "odds": price, "game": o["game"],
                         "record": f"{hit}/{n}", "low": min(v), "cushion": round(avg - line, 1),
                         "rate": hit / n, "z": z, "dec": dec,
                         "prob": (hit + PRIOR * VIG / dec) / (n + PRIOR)})
    for tier in TIERS:
        pool = [x for x in legs if x["rate"] >= tier]
        pool.sort(key=lambda x: (math.log(x["prob"]) / math.log(x["dec"]), x["z"]), reverse=True)
        pool = pool[:30]
        for k in range(4, 8):
            found = [c for c in combinations(pool, k)
                     if len({x["player"] for x in c}) == k and math.prod(x["dec"] for x in c) >= TARGET]
            if found:
                best = max(found, key=lambda c: (math.prod(x["prob"] for x in c), sum(x["z"] for x in c)))
                return {"date": today, "seeds_checked": bottom is not None, "tier": round(tier * 100),
                        "same_game": len({x["game"] for x in best}) < k,
                        "odds": round((math.prod(x["dec"] for x in best) - 1) * 100),
                        "chance": round(math.prod(VIG / x["dec"] for x in best) * 100),
                        "legs": [{a: b for a, b in x.items() if a not in ("rate", "z", "dec", "prob")} for x in best],
                        "result": "pending"}
    return None

def grade(day, data):
    col = data["cols"].index
    games = {norm(p["name"]): {r[0]: r for r in p["g"]} for p in data["players"]}
    for leg in day["legs"]:
        row = games.get(norm(leg["player"]), {}).get(day["date"])
        if row:
            leg["actual"] = row[col(STATS[leg["stat"]])]
            leg["result"] = "won" if leg["actual"] >= leg["line"] else "lost"
        elif data["through"] >= day["date"]:
            leg["result"] = "void"      # did not play
    res = [leg.get("result") for leg in day["legs"]]
    if "lost" in res:
        day["result"] = "lost"
    elif all(res):
        day["result"] = "won" if "won" in res else "void"

def main():
    data = json.loads((ROOT / "site" / "data.json").read_text())
    odds_file = ROOT / "data" / "odds.json"
    odds = json.loads(odds_file.read_text()) if odds_file.exists() else {"players": {}}
    today = datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    skip = injured()
    bottom = bottom_teams()
    (ROOT / "site" / "bottom.json").write_text(json.dumps(sorted(bottom) if bottom else []))
    OUT.parent.mkdir(exist_ok=True)
    for filename, picker in (("safe.json", pick_safe),):
        path = OUT.parent / filename
        history = json.loads(path.read_text()) if path.exists() else []
        for day in history:
            if day["result"] == "pending":
                grade(day, data)
        if not any(d["date"] == today for d in history):   # one pick a day, never rewritten
            new = picker(data, odds, today, skip or set())
            if new:
                new["injuries_checked"] = skip is not None
                history.insert(0, new)
            else:
                print(f"{filename}: no qualifying parlay today.")
        have = any(d["date"] == today for d in history)
        games = any(o["date"] == today for o in odds["players"].values())
        reason = "" if have else ("Not enough legs met the rules to reach +100 with 4 to 7 players."
                                  if games else "No odds were available for today when this ran.")
        (ROOT / "site" / "status.json").write_text(json.dumps({"date": today, "reason": reason}))
        path.write_text(json.dumps(history, indent=1))
        (ROOT / "site" / filename).write_text(json.dumps(history))

if __name__ == "__main__":
    main()
