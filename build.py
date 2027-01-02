"""Download NBA box scores, load them into SQLite, export JSON for the site."""
import io, json, os, sqlite3, sys, urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
import pandas as pd
import reference

SEASON = int(os.getenv("SEASON", "2027"))  # named by end year: 2027 = 2026-27
URL = ("https://github.com/sportsdataverse/sportsdataverse-data/releases/download/"
       f"espn_nba_player_boxscores/player_box_{SEASON}.parquet")
# SportsDataverse can lag by a day or more, so newer finished games come straight from ESPN.
ESPN = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/"
ROOT = Path(__file__).parent
# The NBA Cup championship does not count toward season stats.
EXCLUDE_GAMES = {401909456}  # 2026-12-11 BOS vs SA
# All-Star and exhibition sides are not among the 30 NBA teams.
TEAMS = set("ATL BKN BOS CHA CHI CLE DAL DEN DET GS HOU IND LAC LAL MEM MIA MIL MIN NO NY OKC ORL PHI PHX POR SA SAC TOR UTAH WSH".split())
STATS = {"min": "minutes", "pts": "points", "reb": "rebounds", "ast": "assists",
         "fgm": "field_goals_made", "fga": "field_goals_attempted",
         "tpm": "three_point_field_goals_made", "tpa": "three_point_field_goals_attempted",
         "pf": "fouls", "gs": "starter"}

def load():
    with urllib.request.urlopen(URL, timeout=120) as r:
        df = pd.read_parquet(io.BytesIO(r.read()))
    # regular season only, players who actually appeared
    df = df[(df.season_type == 2) & (df.did_not_play == False) & (df.minutes > 0)
            & ~df.game_id.isin(EXCLUDE_GAMES) & df.team_abbreviation.isin(TEAMS)]
    out = pd.DataFrame({
        "game_id": df.game_id, "date": df.game_date.astype(str).str[:10],
        "player_id": df.athlete_id, "player": df.athlete_display_name,
        "team": df.team_abbreviation, "opp": df.opponent_team_abbreviation,
        "home": (df.home_away == "home").astype(int),
        **{k: df[v].fillna(0).astype(int) for k, v in STATS.items()}})
    if out.empty:
        sys.exit("No rows returned; keeping the previous site.")
    return out

def espn(path):
    for attempt in (1, 2):
        try:
            with urllib.request.urlopen(ESPN + path, timeout=30) as r:
                return json.load(r)
        except Exception:
            if attempt == 2:
                raise

def box_score(game_id, day, sides):
    """One finished game as rows. `sides` maps team -> (opponent, is_home, final score)."""
    rows = []
    for block in espn(f"summary?event={game_id}")["boxscore"]["players"]:
        team = block["team"]["abbreviation"]
        opp, home, score = sides[team]
        table = block["statistics"][0]
        cols = table.get("names") or table["labels"]
        scored = 0
        for a in table["athletes"]:
            if a.get("didNotPlay") or not a.get("stats"):
                continue
            stat = dict(zip(cols, a["stats"]))
            if stat["MIN"] in ("", "--") or int(stat["MIN"]) <= 0:
                continue
            fgm, fga = stat["FG"].split("-")
            tpm, tpa = stat["3PT"].split("-")
            scored += int(stat["PTS"])
            rows.append({"game_id": game_id, "date": day, "player_id": int(a["athlete"]["id"]),
                "player": a["athlete"]["displayName"], "team": team, "opp": opp, "home": home,
                "min": int(stat["MIN"]), "pts": int(stat["PTS"]), "reb": int(stat["REB"]),
                "ast": int(stat["AST"]), "fgm": int(fgm), "fga": int(fga),
                "tpm": int(tpm), "tpa": int(tpa), "pf": int(stat["PF"]),
                "gs": int(bool(a.get("starter")))})
        # guards against a half-filled or misread box score
        if scored != score:
            raise ValueError(f"{team} players add to {scored} points, final score is {score}")
    if {r["team"] for r in rows} != set(sides):
        raise ValueError("a team is missing from the box score")
    return rows

def recent(have, latest):
    """Finished games ESPN has that SportsDataverse does not, plus dates still incomplete."""
    today = datetime.now(ZoneInfo("America/New_York")).date()
    day = date.fromisoformat(latest) - timedelta(days=1)  # the latest date may be partial
    rows, open_dates, added, failed = [], set(), 0, []
    while day <= today:
        iso = day.isoformat()
        try:
            events = espn(f"scoreboard?dates={day:%Y%m%d}").get("events", [])
        except Exception as e:
            failed.append(f"{iso} schedule: {e}")
            open_dates.add(iso)
            events = []
        for ev in events:
            try:
                game_id = int(ev["id"])
                comp = ev["competitions"][0]["competitors"]
                teams = [c["team"]["abbreviation"] for c in comp]
                if (ev["season"]["type"] != 2 or game_id in EXCLUDE_GAMES
                        or game_id in have or not set(teams) <= TEAMS):
                    continue
                status = ev["status"]["type"]
                if not status["completed"]:
                    if status.get("state") != "post":  # postponed games are not coming
                        open_dates.add(iso)
                    continue
                sides = {teams[i]: (teams[1 - i], int(comp[i]["homeAway"] == "home"),
                                    int(comp[i]["score"])) for i in (0, 1)}
                rows += box_score(game_id, iso, sides)
                added += 1
            except Exception as e:
                failed.append(f"{iso} game {ev.get('id')}: {e!r}")
                open_dates.add(iso)
        day += timedelta(days=1)
    print(f"::notice::ESPN added {added} finished game(s) newer than SportsDataverse ({latest}).")
    if failed:
        print(f"::warning::ESPN: {len(failed)} request(s) failed. First: {failed[0]}")
    return pd.DataFrame(rows), sorted(open_dates)

def check(out):
    if out.duplicated(["game_id", "player_id"]).any():
        sys.exit("Duplicate player-game rows; check the source.")

def team_ranks(games):
    """League rank by record and by defence going into each game date, plus both now.
    Each entry is [rank, wins, losses, defence rank, points allowed, 3PM defence rank,
    threes allowed]. #1 has the best win percentage (ties: better point difference), or
    allows the fewest points (or made threes) per game."""
    score = games.groupby(["date", "game_id", "team", "opp"], as_index=False)[["pts", "tpm"]].sum()
    other = score[["game_id", "team", "pts", "tpm"]].rename(
        columns={"team": "opp", "pts": "against", "tpm": "tpm_against"})
    score = score.merge(other, on=["game_id", "opp"])
    def table(past):
        rows = [(team, int((g.pts > g.against).sum()), len(g), (g.pts - g.against).mean())
                for team, g in past.groupby("team")]
        rows.sort(key=lambda r: (r[1] / r[2], r[3]), reverse=True)
        allowed = past.groupby("team").against.mean()
        order = allowed.rank(method="min")
        threes = past.groupby("team").tpm_against.mean()
        three_order = threes.rank(method="min")
        return {team: [i, won, n - won, int(order[team]), round(float(allowed[team]), 1),
                       int(three_order[team]), round(float(threes[team]), 1)]
                for i, (team, won, n, _) in enumerate(rows, 1)}
    before = {day: table(score[score.date < day]) for day in sorted(score.date.unique())}
    return before, table(score)

def final_scores(games):
    """"date|team" -> [team points, opponent points], added up from the player rows."""
    total = games.groupby(["date", "team", "opp"]).pts.sum()
    return {f"{d}|{t}": [int(pts), int(total[(d, o, t)])]
            for (d, t, o), pts in total.items() if (d, o, t) in total.index}

def main():
    games = load()
    extra, open_dates = recent(set(games.game_id), games.date.max())
    if not extra.empty:
        games = pd.concat([games, extra], ignore_index=True)
    check(games)
    with sqlite3.connect(ROOT / "nba.db") as db:
        games.to_sql("player_games", db, if_exists="replace", index=False)
        db.execute("CREATE UNIQUE INDEX ix_pg ON player_games(game_id, player_id)")
    players = []
    exits = reference.early_exits()
    for pid, g in games.sort_values(["date", "game_id"], ascending=False).groupby("player_id"):
        first = g.iloc[0]
        players.append({"id": int(pid), "name": first.player, "team": first.team,
            "g": [[r.date, r.opp, int(r.home)] + [int(getattr(r, k)) for k in STATS]
                  for r in g.itertuples()]})
    for p in players:
        p["hurt"] = [d for d, names in exits.items() if reference.key(p["name"]) in names]
    ranks, ranks_now = team_ranks(games)
    data = {"ranks": ranks, "ranks_now": ranks_now, "scores": final_scores(games), "season": f"{SEASON-1}-{str(SEASON)[2:]}", "through": games.date.max(),
            "open_dates": open_dates,  # game days with results still missing
            "cols": ["date", "opp", "home", *STATS], "players": players}
    (ROOT / "site" / "data.json").write_text(json.dumps(data, separators=(",", ":")))
    print(f"{len(games)} rows, {len(players)} players, through {data['through']}")

if __name__ == "__main__":
    main()
