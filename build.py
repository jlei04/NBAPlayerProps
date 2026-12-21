"""Download NBA box scores, load them into SQLite, export JSON for the site."""
import io, json, os, sqlite3, sys, urllib.request
from pathlib import Path
import pandas as pd

SEASON = int(os.getenv("SEASON", "2027"))  # named by end year: 2027 = 2026-27
URL = ("https://github.com/sportsdataverse/sportsdataverse-data/releases/download/"
       f"espn_nba_player_boxscores/player_box_{SEASON}.parquet")
ROOT = Path(__file__).parent
# The NBA Cup championship does not count toward season stats.
EXCLUDE_GAMES = {401909456}  # 2026-12-11 BOS vs SA
# All-Star and exhibition sides are not among the 30 NBA teams.
TEAMS = set("ATL BKN BOS CHA CHI CLE DAL DEN DET GS HOU IND LAC LAL MEM MIA MIL MIN NO NY OKC ORL PHI PHX POR SA SAC TOR UTAH WSH".split())
STATS = {"min": "minutes", "pts": "points", "reb": "rebounds", "ast": "assists",
         "fgm": "field_goals_made", "fga": "field_goals_attempted",
         "tpm": "three_point_field_goals_made", "tpa": "three_point_field_goals_attempted"}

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
    if out.duplicated(["game_id", "player_id"]).any():
        sys.exit("Duplicate player-game rows; check the source.")
    return out

def main():
    games = load()
    with sqlite3.connect(ROOT / "nba.db") as db:
        games.to_sql("player_games", db, if_exists="replace", index=False)
        db.execute("CREATE UNIQUE INDEX ix_pg ON player_games(game_id, player_id)")
    players = []
    for pid, g in games.sort_values(["date", "game_id"], ascending=False).groupby("player_id"):
        first = g.iloc[0]
        players.append({"id": int(pid), "name": first.player, "team": first.team,
            "g": [[r.date, r.opp, int(r.home)] + [int(getattr(r, k)) for k in STATS]
                  for r in g.itertuples()]})
    data = {"season": f"{SEASON-1}-{str(SEASON)[2:]}", "through": games.date.max(),
            "cols": ["date", "opp", "home", *STATS], "players": players}
    (ROOT / "site" / "data.json").write_text(json.dumps(data, separators=(",", ":")))
    print(f"{len(games)} rows, {len(players)} players, through {data['through']}")

if __name__ == "__main__":
    main()
