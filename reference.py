"""Betting log, and estimated prices from it for when the month's odds credits run out."""
import json, re, unicodedata, urllib.request
from datetime import date, timedelta
from pathlib import Path

DATA = Path(__file__).parent / "data"
SCOREBOARD = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates="
KEEP = 5        # past prices used per line
DECAY = 0.7     # each older price counts this much as much as the one after it
MAX_AGE = 30    # ignore prices older than this many days

# team nickname (last word of the full name) -> the stats source's abbreviation
TEAM = dict(x.split(":") for x in (
    "Hawks:ATL Nets:BKN Celtics:BOS Hornets:CHA Bulls:CHI Cavaliers:CLE Mavericks:DAL Nuggets:DEN "
    "Pistons:DET Warriors:GS Rockets:HOU Pacers:IND Clippers:LAC Lakers:LAL Grizzlies:MEM Heat:MIA "
    "Bucks:MIL Timberwolves:MIN Pelicans:NO Knicks:NY Thunder:OKC Magic:ORL 76ers:PHI Suns:PHX "
    "Blazers:POR Spurs:SA Kings:SAC Raptors:TOR Jazz:UTAH Wizards:WSH").split())

def key(name):
    """Name matching between the stats source and DraftKings (same as the page)."""
    s = unicodedata.normalize("NFD", name).lower()
    return re.sub(r" (jr|sr|ii|iii|iv)$", "", re.sub("[^a-z ]", "", s)).replace(" ", "")

def early_exits():
    """Games a player left hurt, from data/early_exits.json:
    {date: {player: "hurt" or "protected"}}. Either way the game is left out of hit rates and
    averages; "protected" also voids a missed leg (DraftKings Early Exit was taken)."""
    f = DATA / "early_exits.json"
    days = json.loads(f.read_text()) if f.exists() else {}
    return {d: {key(n): how for n, how in names.items()} for d, names in days.items()}

def load():
    return {p.stem[4:]: json.loads(p.read_text()) for p in sorted(DATA.glob("log-*.json"))}

def record(odds):
    """Save every line pulled, one file per day, so later pulls never overwrite it."""
    log = load()
    changed = set()
    for name, o in odds.get("players", {}).items():
        day = log.setdefault(o["date"], {})
        old = day.get(name, {"legs": []})
        legs = {(x[0], x[1]): x for x in old["legs"]}
        for stat, line, price in o["legs"]:
            was = legs.get((stat, line))
            if was is None or was[2] != price:
                legs[stat, line] = [stat, line, price] + (was[3:] if was else [])
                changed.add(o["date"])
        entry = {**old, "game": o["game"], "legs": list(legs.values())}
        game = odds.get("spreads", {}).get(o["game"], {})
        if game.get("date") == o["date"]:
            for k in ("spread", "underdog"):
                if k in game and entry.get(k) != game[k]:
                    entry[k] = game[k]
                    changed.add(o["date"])
        day[name] = entry
    save(log, changed)
    return log

def grade(log, data, value):
    """Add what the player actually did as a fourth item on each logged leg."""
    col = data["cols"].index
    games = {key(p["name"]): {r[0]: r for r in p["g"]} for p in data["players"]}
    changed = set()
    for day, players in log.items():
        for name, entry in players.items():
            row = games.get(key(name), {}).get(day)
            if not row:
                continue
            for leg in entry["legs"]:
                if len(leg) == 3:
                    leg.append(value(row, col, leg[0]))
                    changed.add(day)
    save(log, changed)

def save(log, days):
    DATA.mkdir(exist_ok=True)
    for day in days:
        (DATA / f"log-{day}.json").write_text(json.dumps(log[day], separators=(",", ":"), sort_keys=True))

def schedule(today):
    """Today's games from ESPN, by team."""
    with urllib.request.urlopen(SCOREBOARD + today.replace("-", ""), timeout=30) as r:
        events = json.load(r).get("events", [])
    teams = {}
    for ev in events:
        sides = {c["homeAway"]: c["team"] for c in ev["competitions"][0]["competitors"]}
        game = f"{sides['away']['displayName']} @ {sides['home']['displayName']}"
        for t in sides.values():
            teams[t["abbreviation"]] = {"game": game, "started": ev["status"]["type"]["state"] != "pre"}
    return teams

def estimate(prices):
    """One American price from past ones (newest first), weighting recent ones more."""
    chance = [-v / (100 - v) if v < 0 else 100 / (v + 100) for v in prices]
    weight = [DECAY ** i for i in range(len(chance))]
    p = sum(c * w for c, w in zip(chance, weight)) / sum(weight)
    american = -100 * p / (1 - p) if p >= 0.5 else 100 * (1 - p) / p
    return int(5 * round(american / 5))

def build(log, data, odds, today, teams):
    """Lines for players with a game today: real if pulled today, otherwise estimated.
    An estimated leg carries a fourth item: the past [date, price] pairs behind it."""
    team_of = {key(p["name"]): p["team"] for p in data["players"]}
    oldest = (date.fromisoformat(today) - timedelta(days=MAX_AGE)).isoformat()
    seen = {}
    for day in sorted(log, reverse=True):
        if oldest <= day < today:
            for name, entry in log[day].items():
                for leg in entry["legs"]:
                    seen.setdefault(name, {}).setdefault((leg[0], leg[1]), []).append([day, leg[2]])
    real = {n: o for n, o in odds.get("players", {}).items() if o["date"] == today}
    players = {}
    for name in set(seen) | set(real):
        game = teams.get(team_of.get(key(name)))
        if not game:
            continue
        legs = {(x[0], x[1]): x[:3] for x in real.get(name, {}).get("legs", [])}
        for k, past in seen.get(name, {}).items():
            if k not in legs:
                legs[k] = [*k, estimate([v for _, v in past[:KEEP]]), past[:KEEP]]
        players[name] = {"date": today, "game": game["game"], "started": game["started"],
                         "legs": list(legs.values())}
    # spreads pulled today, re-keyed to the schedule's team names (matched on nickname)
    nick = lambda g: tuple(n.split()[-1] for n in g.split(" @ "))
    real_spreads = {nick(g): s for g, s in odds.get("spreads", {}).items() if s["date"] == today}
    spreads = {p["game"]: real_spreads[nick(p["game"])] for p in players.values() if nick(p["game"]) in real_spreads}
    return {"date": today, "updated": today, "players": players, "spreads": spreads}

def summary(log):
    """Every logged line for the page's Odds log tab:
    [stat, line, times hit, times graded, estimated price, date last offered]."""
    lines = {}
    exits = early_exits()
    for day in sorted(log, reverse=True):
        for name, entry in log[day].items():
            for leg in entry["legs"]:
                row = lines.setdefault(name, {}).setdefault((leg[0], leg[1]), [leg[0], leg[1], 0, 0, []])
                if len(leg) > 3 and key(name) not in exits.get(day, {}):
                    row[2] += leg[3] >= leg[1]
                    row[3] += 1
                if len(row[4]) < KEEP:
                    row[4].append([day, leg[2]])
    return {name: [[*row[:4], estimate([v for _, v in row[4]]), row[4][0][0]] for row in rows.values()]
            for name, rows in lines.items()}
