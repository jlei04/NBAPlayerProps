"""Pick one safe parlay a day at +100 or longer and keep a graded history."""
import json, math, re, unicodedata, urllib.request
from datetime import datetime
from statistics import NormalDist
from pathlib import Path
from zoneinfo import ZoneInfo
import reference

# ---- the rules: edit these to change how picks are made ----
MIN_GAMES, MIN_L10 = 15, 0.80
PRIOR = 10          # how many "games" of weight the sportsbook's price gets
VIG = 0.95          # shave the price's implied chance to remove the book's cut
TARGET = 2.0        # decimal payout; 2.0 = +100
TIERS = (1.0, 0.95, 0.90, 0.85, 0.80)   # hit-rate groups, used in this order
FLOORS = (0.90, 0.80)   # first try 90% and up; if no parlay, start again down to 80%
MIN_LEGS, MAX_LEGS = 4, 7
TOP_N, MIN_STARTS = 150, 10  # all-around rank, starts in the last 10
CORE_RANK = 100     # ranks past this sort last within their hit-rate group
STAR_RANK, STAR_BOOST = 20, 0.02   # small sorting nudge for top-20 players
BLOWOUT = 10        # skip players whose team is an underdog by more than this, unless top STAR_RANK
WEAK_WIN = 0.30     # leave out teams winning less than this, unless no parlay can be built without them
TOUGH_3PM = 5       # a 3PM leg against a top-this 3PM defence gets a note and suggested replacements
TOUGH_PENALTY = 0.02    # and is sorted as if its estimated chance were this much lower
MIN_PRICE = -1200   # skip legs shorter than this, e.g. -1500; they are still saved in the log
NEAR_TIE = 0.01            # chances this close are settled by recent buffer
RECENT = 10                # games in that recent buffer
LAST_HITS = 3              # skip a leg missed in any of the player's last this-many games
BACKUPS = 2          # replacement legs suggested for a tough 3PM leg
MIN_BUFFER = 1.0            # average must beat the line by this many standard deviations (or the Poisson equivalent)
POISSON_REB = 3             # rebound lines this low, and every 3PM line, use the Poisson model
STATS = {"PTS": "pts", "REB": "reb", "AST": "ast", "3PM": "tpm"}
INJURIES = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries"
ROOT = Path(__file__).parent
OUT = ROOT / "data" / "safe.json"

def value(row, col, stat):
    """A player's number for one stat in one game. PRA is points + rebounds + assists."""
    if stat == "PRA":
        return row[col("pts")] + row[col("reb")] + row[col("ast")]
    return row[col(STATS[stat])]

def mean_sd(v):
    avg = sum(v) / len(v)
    return avg, math.sqrt(sum((x - avg) ** 2 for x in v) / len(v))

def model(v, stat, line):
    """(chance of reaching `line`, buffer in standard deviations) from a player's game values.
    Low-count legs use Poisson, which has no negative values; its buffer is the normal
    z-score with the same chance, so MIN_BUFFER means the same thing for both."""
    avg, sd = mean_sd(v)
    if stat == "3PM" or (stat == "REB" and line <= POISSON_REB):
        term, below = math.exp(-avg), 0.0
        for k in range(math.ceil(line)):          # P(X < line)
            below += term
            term *= avg / (k + 1)
        p = 1 - below
        return p, NormalDist().inv_cdf(min(max(p, 1e-9), 1 - 1e-9))
    # normal: the half step is because stats are whole numbers (8+ means above 7.5)
    return NormalDist().cdf((avg - line + 0.5) / (sd or 1)), (avg - line) / (sd or 1)

def norm(s):
    return re.sub("[^a-z]", "", unicodedata.normalize("NFD", s).lower())

def injured():
    """Names listed Out (day-to-day, doubtful and questionable stay in); None if the feed fails."""
    try:
        with urllib.request.urlopen(INJURIES, timeout=30) as r:
            teams = json.load(r)["injuries"]
        return {norm(i["athlete"]["displayName"]) for t in teams for i in t["injuries"]
                if i["status"].lower().startswith("out")}
    except Exception as e:
        print("Injury feed unavailable:", e)
        return None

def healthy(p):
    """A player's games, leaving out any he left hurt."""
    return [r for r in p["g"] if r[0] not in p.get("hurt", [])]

def ranking(data):
    """Top players by points + rebounds + assists + threes per game."""
    col = data["cols"].index
    rows = []
    for p in data["players"]:
        n = len(p["g"])
        if n < MIN_GAMES:       # same minimum the legs use
            continue
        full = healthy(p) or p["g"]
        avg = {k: sum(r[col(k)] for r in full) / len(full) for k in ("pts", "reb", "ast", "tpm")}
        rows.append({"name": p["name"], "team": p["team"], "gp": n, **avg, "total": sum(avg.values()),
                     "starts": sum(r[col("gs")] for r in p["g"][:10])})
    rows.sort(key=lambda x: x["total"], reverse=True)
    return [{**x, "rank": i, "eligible": x["starts"] >= MIN_STARTS} for i, x in enumerate(rows[:TOP_N], 1)]

def eligible(data):
    return {norm(x["name"]) for x in ranking(data) if x["eligible"]}

def break_ties(pool, group, score):
    """Within a group, legs within NEAR_TIE of the best remaining chance are reordered
    by recent buffer. `pool` is already sorted by group, then chance."""
    out, rest = [], list(pool)
    while rest:
        top = rest[0]
        n = 1
        while n < len(rest) and group(rest[n]) == group(top) and score(top) - score(rest[n]) <= NEAR_TIE:
            n += 1
        out += sorted(rest[:n], key=lambda x: -x["recent_z"])    # stable: equal buffers keep their order
        rest = rest[n:]
    return out

def ordered(legs, floor):
    """Every leg at or above the floor, in the order the parlay takes them."""
    def group(x):
        return (-next(t for t in TIERS if x["rate"] >= t), x["rank"] > CORE_RANK)
    def score(x):
        return x["prob"] + (STAR_BOOST if x["rank"] <= STAR_RANK else 0) - (TOUGH_PENALTY if x.get("tough") else 0)
    def order(x):
        return (*group(x), -score(x), x["rank"], -x["z"])
    longest, shortest = {}, {}     # same player, stat and hit rate: the longest and shortest price
    for x in legs:
        k = (x["player"], x["stat"], x["rate"])
        if x["rate"] >= floor:
            if k not in longest or x["dec"] > longest[k]["dec"]:
                longest[k] = x
            if k not in shortest or x["dec"] < shortest[k]["dec"]:
                shortest[k] = x
    def arrange(found):
        return break_ties(sorted(found, key=order), group, score)
    pool = arrange(longest.values())
    # The longer price is the default. If another leg in the same group sits ahead of it
    # by NEAR_TIE or less, the shorter line competes instead.
    final = {}
    for i, x in enumerate(pool):
        rival = any((y["player"], y["stat"]) != (x["player"], x["stat"]) and group(y) == group(x)
                    and abs(score(y) - score(x)) <= NEAR_TIE for y in pool[:i])
        k = (x["player"], x["stat"], x["rate"])
        final[k] = shortest[k] if rival else x
    pool = arrange(final.values())
    return pool

def choose(legs, floor):
    """Take legs by hit-rate group, then ranks 1-100 before 101-150, then estimated chance,
    nudged up for top-ranked players. Near-equal chances go to the bigger recent buffer.
    Only legs at or above the floor are used. A player may appear more than once, but only once per stat. A leg is passed over
    only if taking it would put +100 out of reach."""
    pool = ordered(legs, floor)
    picked, used, total = [], set(), 1.0
    for i, x in enumerate(pool):
        key = (x["player"], x["stat"])
        if key in used:
            continue
        best = {}                       # longest price still open for each other player and stat
        for y in pool[i + 1:]:
            k = (y["player"], y["stat"])
            if k != key and k not in used:
                best[k] = max(y["dec"], best.get(k, 1.0))
        room = MAX_LEGS - len(picked) - 1
        if total * x["dec"] * math.prod(sorted(best.values(), reverse=True)[:room]) < TARGET:
            continue
        picked.append(x)
        used.add(key)
        total *= x["dec"]
        if total >= TARGET and len(picked) >= MIN_LEGS:
            return picked
        if len(picked) == MAX_LEGS:
            break
    return None

def extra_legs(picked):
    """Runner-up legs to list: one for each leg a player has beyond his first
    (two legs need one, three need two)."""
    return len(picked) - len({x["player"] for x in picked})

def runner_ups(legs, picked):
    """Next legs in line for when players repeat in a parlay, in case the sportsbook pays
    under +100 for it. Skips players who already have two or more legs."""
    need = extra_legs(picked)
    if not need:
        return []
    count = {}
    for x in picked:
        count[x["player"]] = count.get(x["player"], 0) + 1
    used = {(x["player"], x["stat"]) for x in picked}
    out, taken = [], {p for p, n in count.items() if n > 1}
    for x in ordered(legs, FLOORS[-1]):
        if len(out) < need and x["player"] not in taken and (x["player"], x["stat"]) not in used:
            out.append(x)
            taken.add(x["player"])
    return out

def tough_three(data, leg, day):
    """True for a 3PM leg whose opponent ranked in the top TOUGH_3PM at allowing threes going into `day`."""
    if leg["stat"] != "3PM":
        return False
    player = next((p for p in data["players"] if norm(p["name"]) == norm(leg["player"])), None)
    teams = [reference.TEAM.get(t.split(" ")[-1]) for t in leg["game"].split(" @ ")]
    if not player or player["team"] not in teams:
        return False
    opp = next(t for t in teams if t != player["team"])
    r = data.get("ranks", {}).get(day, {}).get(opp) or data.get("ranks_now", {}).get(opp)
    return bool(r) and len(r) > 5 and r[5] <= TOUGH_3PM

def swaps(data, legs, picked, day):
    """Next legs in line to use instead of a 3PM leg against a tough 3PM defence."""
    if not any(tough_three(data, x, day) for x in picked):
        return []
    used = {(x["player"], x["stat"]) for x in picked}
    out, taken = [], set()
    for x in ordered(legs, FLOORS[-1]):
        if (len(out) < BACKUPS and x["player"] not in taken and (x["player"], x["stat"]) not in used
                and not tough_three(data, x, day)):
            out.append(x)
            taken.add(x["player"])
    return out

def shown(x):
    """A leg as saved for the page, without the working numbers."""
    return {a: b for a, b in x.items() if a not in ("rate", "z", "recent_z", "dec", "prob", "weak", "tough")}

def weak_team(data, team, day):
    """True if the team had won fewer than WEAK_WIN of its games going into `day`."""
    r = data.get("ranks", {}).get(day, {}).get(team) or data.get("ranks_now", {}).get(team)
    return bool(r) and r[1] / (r[1] + r[2]) < WEAK_WIN       # r is [rank, wins, losses, ...]

def build_from(legs, floors=FLOORS):
    """The first parlay the floors allow, or None."""
    for floor in floors:
        best = choose(legs, floor)
        if best:
            return best

def strong_pool(legs):
    """Legs without weak teams; all of them if no parlay can be built that way."""
    keep = [x for x in legs if not x["weak"]]
    return keep if build_from(keep) else legs

def blowout_dog(game, team):
    """True if this team is the underdog by more than BLOWOUT points. `game` is its spread entry."""
    dog = game.get("underdog", "")
    return game.get("spread", 0) > BLOWOUT and reference.TEAM.get(dog.split(" ")[-1]) == team

def candidates(data, odds, today, skip):
    """Every leg that passes the rules today."""
    ranks = {norm(x["name"]): x["rank"] for x in ranking(data) if x["eligible"]}
    col = data["cols"].index
    players = {norm(p["name"]): p for p in data["players"]}
    legs, spreads = [], odds.get("spreads", {})
    for name, o in odds["players"].items():
        p = players.get(norm(name))
        if not p or o["date"] != today or norm(name) in skip or norm(name) not in ranks:
            continue
        game = spreads.get(o["game"], {})
        if game.get("date") != today:
            game = {}
        if blowout_dog(game, p["team"]) and ranks[norm(name)] > STAR_RANK:
            continue
        spread = game.get("spread")
        for stat, line, price, *past in o["legs"]:
            if price < MIN_PRICE:
                continue
            v = [value(r, col, stat) for r in healthy(p)]
            n = len(v)
            if n < MIN_GAMES:
                continue
            avg = sum(v) / n
            z = model(v, stat, line)[1]           # buffer, comparable across stats
            hit = sum(x >= line for x in v)
            last = [x >= line for x in v[:10]]
            if not all(last[:LAST_HITS]):
                continue
            if z < MIN_BUFFER or hit / n < TIERS[-1] or sum(last) / len(last) < MIN_L10:
                continue
            r = v[:RECENT]                        # newest games first
            dec = 1 + (100 / -price if price < 0 else price / 100)
            legs.append({"player": name, "rank": ranks[norm(name)], "stat": stat, "line": line, "odds": price, "game": o["game"], "spread": spread,
                         "record": f"{hit}/{n}", "low": min(v), "cushion": round(avg - line, 1),
                         "rate": hit / n, "z": z, "recent_z": model(r, stat, line)[1], "dec": dec,
                         "prob": (hit + PRIOR * VIG / dec) / (n + PRIOR),
                         "weak": weak_team(data, p["team"], today)})
            legs[-1]["tough"] = tough_three(data, legs[-1], today)
            if past:      # estimated from earlier DraftKings prices
                legs[-1]["seen"] = past[0][:3]
    return legs

def pick_safe(data, odds, today, skip):
    """The day's parlay, or None."""
    legs = candidates(data, odds, today, skip)
    pool = strong_pool(legs)
    best = build_from(pool)
    if not best:
        return None
    # legs that would have been in the parlay if weak teams were allowed
    skipped = [x for x in build_from(legs) or [] if x["weak"]] if len(pool) < len(legs) else []
    return {"date": today, "tier": round(next(t for t in TIERS if min(x["rate"] for x in best) >= t) * 100),
            "reference": any("seen" in x for x in best),
            "same_game": len({x["game"] for x in best}) < len(best),
            "odds": round((math.prod(x["dec"] for x in best) - 1) * 100),
            "chance": round(math.prod(VIG / x["dec"] for x in best) * 100),
            "legs": [shown(x) for x in best],
            "backups": [shown(x) for x in runner_ups(pool, best)],
            "skipped": [shown(x) for x in skipped],
            "weak_used": any(x["weak"] for x in best),
            "result": "pending"}

def protected(date):
    """Players whose missed legs DraftKings voided that day."""
    return {n for n, how in reference.early_exits().get(date, {}).items() if how == "protected"}

def grade(day, data):
    col = data["cols"].index
    voided = protected(day["date"])
    games = {norm(p["name"]): {r[0]: r for r in p["g"]} for p in data["players"]}
    # skipped legs are graded too, to judge the filter; they never change the day's result
    for leg in day["legs"] + day.get("skipped", []):
        row = games.get(norm(leg["player"]), {}).get(day["date"])
        if row:
            leg["actual"] = value(row, col, leg["stat"])
            leg["result"] = "won" if leg["actual"] >= leg["line"] else "lost"
            if leg["result"] == "lost" and reference.key(leg["player"]) in voided:
                leg["result"] = "void"
        elif data["through"] >= day["date"] and day["date"] not in data.get("open_dates", []):
            leg["result"] = "void"      # did not play
    res = [leg.get("result") for leg in day["legs"]]
    if "lost" in res:
        day["result"] = "lost"
    elif all(res):
        day["result"] = "won" if "won" in res else "void"
    if "void" in res:           # a voided leg drops out and the payout shrinks
        kept = [l["odds"] for l in day["legs"] if l.get("result") != "void"]
        total = math.prod(1 + (100 / -o if o < 0 else o / 100) for o in kept)
        day["settled_odds"] = round((total - 1) * 100)

def main():
    data = json.loads((ROOT / "site" / "data.json").read_text())
    odds_file = ROOT / "data" / "odds.json"
    odds = json.loads(odds_file.read_text()) if odds_file.exists() else {"players": {}}
    today = datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    log = reference.record(odds)
    reference.grade(log, data, value)
    (ROOT / "site" / "log.json").write_text(json.dumps(reference.summary(log), separators=(",", ":")))
    # out of credits: pick from today's schedule using prices seen earlier
    ref = {}
    if odds.get("out_month") == today[:7]:
        try:
            ref = reference.build(log, data, odds, today, reference.schedule(today))
        except Exception as e:
            print("::warning::Reference odds unavailable:", e)
    (ROOT / "site" / "reference.json").write_text(json.dumps(ref, separators=(",", ":")))
    if ref:
        odds = ref
        # only games that have not tipped off can be picked
        pickable = {**ref, "players": {n: o for n, o in ref["players"].items() if not o["started"]}}
    else:
        pickable = odds
    (ROOT / "site" / "rankings.json").write_text(json.dumps(ranking(data)))
    skip = injured()
    OUT.parent.mkdir(exist_ok=True)
    for filename, picker in (("safe.json", pick_safe),):
        path = OUT.parent / filename
        history = json.loads(path.read_text()) if path.exists() else []
        for day in history:
            if day["result"] == "pending" or protected(day["date"]):
                grade(day, data)
        if not any(d["date"] == today for d in history):   # one pick a day, never rewritten
            new = picker(data, pickable, today, skip or set())
            if new:
                new["injuries_checked"] = skip is not None
                history.insert(0, new)
            else:
                print(f"{filename}: no qualifying parlay today.")
        for day in history:     # add runner-ups to a pick saved without them; its legs stay as they are
            # never once a leg is graded: today's results would leak into the choice
            if (day["date"] == today and day["result"] == "pending" and not any("result" in x for x in day["legs"])
                    and len(day.get("backups", [])) < extra_legs(day["legs"])):
                legs = candidates(data, pickable, today, skip or set())
                day["backups"] = [shown(x) for x in runner_ups(strong_pool(legs), day["legs"])]
        for day in history:     # replacements for today's tough 3PM legs; the pick itself stays as it is
            if (day["date"] == today and day["result"] == "pending" and "swaps" not in day
                    and not any("result" in x for x in day["legs"])
                    and any(tough_three(data, x, today) for x in day["legs"])):
                legs = candidates(data, pickable, today, skip or set())
                day["swaps"] = [shown(x) for x in swaps(data, strong_pool(legs), day["legs"], today)]
        have = any(d["date"] == today for d in history)
        games = any(o["date"] == today for o in odds["players"].values())
        reason = "" if have else ("Not enough legs met the rules to reach +100 with 4 to 7 legs, even at the 80% floor."
                                  if games else "No past DraftKings lines match today's games." if ref
                                  else "No odds were available for today when this ran.")
        (ROOT / "site" / "status.json").write_text(json.dumps({"date": today, "reason": reason}))
        path.write_text(json.dumps(history, indent=1))
        (ROOT / "site" / filename).write_text(json.dumps(history))

if __name__ == "__main__":
    main()
