"""Pull DraftKings alternate player lines from The Odds API, within a credit cap."""
import json, os, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

KEY = os.getenv("ODDS_API_KEY")
CAP = 490            # stop before usage passes this (free plan is 500 a month)
MIN_PRICE = -1000    # drop anything shorter, e.g. -1200
MARKETS = {          # 1 credit each per game
    "player_points_alternate": "PTS",
    "player_rebounds_alternate": "REB",
    "player_assists_alternate": "AST",
    "player_threes_alternate": "3PM",
}
# PRA is pulled only on these days to save credits (0 = Monday ... 6 = Sunday)
PRA_DAYS = {0, 2, 4}                      # Monday, Wednesday, Friday
PRA_MARKET = "player_points_rebounds_assists_alternate"

def markets_for(now):
    """The markets to pull on this New York day."""
    extra = {PRA_MARKET: "PRA"} if now.astimezone(NY).weekday() in PRA_DAYS else {}
    return {**MARKETS, **extra}

BASE = "https://api.the-odds-api.com/v4/sports"
OUT = Path(__file__).parent / "data" / "odds.json"
NY = ZoneInfo("America/New_York")

class OutOfCredits(Exception):
    pass

def pull_spreads(store, now, today, used):
    """Spreads for all of today's unstarted games in one call (1 credit). Returns usage."""
    if used + 1 > CAP:
        return used
    try:
        games, head = get("/basketball_nba/odds", bookmakers="draftkings",
                          markets="spreads", oddsFormat="american")
    except SystemExit as e:             # a spread problem must not block player odds
        print("Spreads unavailable:", e)
        return used
    spreads = store.setdefault("spreads", {})
    for g in games:
        start = datetime.fromisoformat(g["commence_time"].replace("Z", "+00:00"))
        if start <= now or start.astimezone(NY).date().isoformat() != today:
            continue                    # skip live lines and other days
        sides = [o for b in g.get("bookmakers", []) for m in b["markets"]
                 if m["key"] == "spreads" for o in m["outcomes"]]
        if sides:
            entry = {"date": today, "spread": abs(sides[0]["point"])}
            dog = [o["name"] for o in sides if o["point"] > 0]   # the side getting points
            if dog:
                entry["underdog"] = dog[0]
            spreads[f"{g['away_team']} @ {g['home_team']}"] = entry
    return int(float(head["x-requests-used"]))

def get(path, **params):
    url = f"{BASE}{path}?" + urllib.parse.urlencode({"apiKey": KEY, **params})
    try:
        with urllib.request.urlopen(url, timeout=60) as r:
            return json.load(r), r.headers
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        if "OUT_OF_USAGE_CREDITS" in body:
            raise OutOfCredits
        raise SystemExit(f"Odds API error {e.code}: {body[:200]}")

def main(now=None):
    if not KEY:
        raise SystemExit("ODDS_API_KEY is not set.")
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(NY).date().isoformat()
    month = today[:7]
    markets = markets_for(now)
    store = json.loads(OUT.read_text()) if OUT.exists() else {}
    store.setdefault("players", {})
    # games already paid for today are skipped, so a re-run only fills in gaps
    pulled = {k: v for k, v in store.get("pulled", {}).items() if v == today}
    store["pulled"] = pulled

    def save():
        OUT.parent.mkdir(exist_ok=True)
        OUT.write_text(json.dumps(store, separators=(",", ":"), sort_keys=True))

    used = store.get("used", 0)
    try:
        _, head = get("/")                      # free call: reports usage
        used = int(float(head["x-requests-used"]))
        events, _ = get("/basketball_nba/events")   # also free
        def upcoming(ev):
            start = datetime.fromisoformat(ev["commence_time"].replace("Z", "+00:00"))
            return start > now and start.astimezone(NY).date().isoformat() == today
        if any(upcoming(ev) for ev in events):
            used = pull_spreads(store, now, today, used)
        for ev in events:
            start = datetime.fromisoformat(ev["commence_time"].replace("Z", "+00:00"))
            if start <= now or start.astimezone(NY).date().isoformat() != today or ev["id"] in pulled:
                continue
            if used + len(markets) > CAP:
                raise OutOfCredits
            data, head = get(f"/basketball_nba/events/{ev['id']}/odds",
                             bookmakers="draftkings", markets=",".join(markets),
                             oddsFormat="american")
            used = int(float(head["x-requests-used"]))
            found = {}
            for book in data.get("bookmakers", []):
                for m in book["markets"]:
                    stat = markets.get(m["key"])
                    for o in m["outcomes"]:
                        if stat and o["name"] == "Over" and o["price"] >= MIN_PRICE:
                            # Over 14.5 is the same as "15+"
                            found.setdefault(o["description"], []).append(
                                [stat, int(o["point"] // 1) + 1, int(o["price"])])
            game = f"{ev['away_team']} @ {ev['home_team']}"
            for name, legs in found.items():
                store["players"][name] = {"date": today, "game": game, "legs": legs}
            if found:
                store["updated"] = today
                pulled[ev["id"]] = today
            else:
                print(f"No DraftKings lines yet for {game}")
        store.pop("last_run", None)
        store.pop("out_month", None)
        if used + len(markets) > CAP:
            store["out_month"] = month
    except OutOfCredits:
        store["out_month"] = month              # keep the last odds we have
    finally:
        store["used"] = used        # keep what was paid for, even after an error
        save()
    print(f"Credits used this month: {used}. Out: {store.get('out_month') == month}")

if __name__ == "__main__":
    main()
