# Hoop Sheet

NBA player stats (PTS, REB, AST, FG, 3PT) for 2026-27, rebuilt daily. Free: GitHub Actions + GitHub Pages.

## Run locally
    pip install -r requirements.txt
    python build.py
    python -m http.server -d site 8000     # open http://localhost:8000

## Publish
1. Create a **public** GitHub repo (free Pages needs public) and push this folder to `main`,
   including the hidden `.github` folder. Use git rather than drag-and-drop upload.
2. Repo Settings > Pages > Source: **GitHub Actions**.
3. Actions tab > Update stats > Run workflow.
4. Share `https://<your-username>.github.io/<repo-name>/` with friends.

## Notes
- The site is public to anyone with the link. It holds only game stats.
- Data: SportsDataverse releases, built from ESPN. Keep that attribution.
- If the source is late, the site shows an older "games through" date.
- GitHub pauses scheduled workflows in public repos after 60 days without repo activity; re-enable in the Actions tab.
- The NBA Cup final is left out, as in official season stats (`EXCLUDE_GAMES` in `build.py`).
- Next season: set `SEASON=2028` and update `EXCLUDE_GAMES`.

## Query the database
    sqlite3 nba.db "select player, avg(pts) p from player_games group by player_id having count(*)>=10 order by p desc limit 10"

## Changing the parlay rules

After editing `parlay.py`, run `python build.py` and then `python gate.py`.
It warns if the backtest wins fewer than 4 of every 6 days. Nothing is blocked.
The GitHub workflow shows the same warning on the run for an upload.
