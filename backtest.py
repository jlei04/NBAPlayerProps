"""Re-pick a past day using only earlier games. Run build.py first. Does not touch safe.json."""
import json, sys
import parlay

day = sys.argv[1] if len(sys.argv) > 1 else "2026-12-21"
data = json.loads((parlay.ROOT / "site" / "data.json").read_text())
log = json.loads((parlay.ROOT / "data" / f"log-{day}.json").read_text())
date = data["cols"].index("date")

before = {**data, "players": []}
for p in data["players"]:
    games = [r for r in p["g"] if r[date] < day]
    if games:
        before["players"].append({**p, "g": games})

# the log's fourth item is the actual result, so drop it before picking
odds = {"players": {n: {"date": day, "game": o["game"], "legs": [x[:3] for x in o["legs"]]}
                    for n, o in log.items()},
        "spreads": {o["game"]: {"date": day, "spread": o["spread"], "underdog": o.get("underdog", "")}
                    for o in log.values() if "spread" in o}}
pick = parlay.pick_safe(before, odds, day, set())
if not pick:
    sys.exit(f"No qualifying parlay for {day}.")
parlay.grade(pick, data)
paid = f", settles at {pick['settled_odds']:+}" if "settled_odds" in pick else ""
print(f"{day}: +{pick['odds']}, {pick['result']}{paid}  (injuries NOT checked)")
for x in pick["legs"]:
    print(f"  #{x['rank']:<3} {x['player']:<24} {x['line']}+ {x['stat']:<4} {x['odds']:>6}  "
          f"{x['record']:>6}  actual {x.get('actual', '-')}  {x.get('result', 'void')}")
