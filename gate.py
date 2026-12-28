"""Backtest every logged day, save the record for the site, and warn if it is too low.

Run build.py first.
    python gate.py
It only warns: nothing is ever blocked.
"""
import json, os
import backtest, parlay

NEED_WINS, OUT_OF = 4, 6  # warn below 4 wins in every 6 graded days
MIN_DAYS = 5              # one or two picks are too few to judge
def main():
    data = json.loads((parlay.ROOT / "site" / "data.json").read_text())
    days = {}
    for f in sorted((parlay.ROOT / "data").glob("log-*.json")):
        day = f.stem[4:]
        pick = backtest.run(day, data)
        if pick and pick["result"] in ("won", "lost"):
            days[day] = pick["result"]
    won = list(days.values()).count("won")
    lost = len(days) - won
    span = {"from": min(days), "to": max(days)} if days else {}
    (parlay.ROOT / "site" / "backtest.json").write_text(json.dumps({"won": won, "lost": lost, **span}))
    for day, result in days.items():
        print(day, result)
    print(f"Backtest record: {won}-{lost}")

    # in GitHub, only warn when files were uploaded, not on the daily run
    if os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch":
        return
    if len(days) < MIN_DAYS or won * OUT_OF < NEED_WINS * len(days):
        msg = (f"Backtest is {won}-{lost}, below the target of {NEED_WINS} wins per {OUT_OF} days "
               f"(at least {MIN_DAYS} days). Check your parlay.py change.")
        print(("::warning::" if os.getenv("GITHUB_ACTIONS") else "WARNING: ") + msg)

if __name__ == "__main__":
    main()
