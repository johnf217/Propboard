"""
build_nba.py  v1 (Prop Board NBA, 2026-10-27)
Writes the NBA research data for nba.html, in the nba/ folder:
  nba/players.json  - every player's game logs for last season and this one (regular season + playoffs),
                      plus every game's date, teams and score, so the app can work out with/without
                      splits, defense vs position, back-to-backs and rest days on the phone
  nba/schedule.json - games for the next 7 days with tip times
Source: ESPN box scores and schedules as published daily by sportsdataverse on GitHub (free, no key),
the NBA's version of nflverse: https://github.com/sportsdataverse/sportsdataverse-data
Needs: pip install pandas
"""
import io, json, os, re, sys, urllib.request
from datetime import datetime, timezone, timedelta
import pandas as pd

REL = "https://github.com/sportsdataverse/sportsdataverse-data/releases/download"
# ESPN numbers seasons by the year they end: 2027 = the 2026-27 season
STATS = ["mn", "pts", "reb", "ast", "fg3", "stl", "blk", "tov", "fgm", "fga", "fg3a", "ftm", "fta", "oreb", "pf"]
COLS = {"mn": "minutes", "pts": "points", "reb": "rebounds", "ast": "assists", "fg3": "three_point_field_goals_made",
        "stl": "steals", "blk": "blocks", "tov": "turnovers", "fgm": "field_goals_made", "fga": "field_goals_attempted",
        "fg3a": "three_point_field_goals_attempted", "ftm": "free_throws_made", "fta": "free_throws_attempted",
        "oreb": "offensive_rebounds", "pf": "fouls"}
POS = {"PG": "G", "SG": "G", "G": "G", "SF": "F", "PF": "F", "F": "F", "C": "C"}
TYPES = {2: 0, 3: 1, 5: 1}      # regular season = 0; playoffs and play-in = 1 (shown separately in the app)
NBA30 = {"ATL", "BKN", "BOS", "CHA", "CHI", "CLE", "DAL", "DEN", "DET", "GS", "HOU", "IND", "LAC", "LAL", "MEM", "MIA",
         "MIL", "MIN", "NO", "NY", "OKC", "ORL", "PHI", "PHX", "POR", "SA", "SAC", "TOR", "UTAH", "WSH"}   # ESPN's abbreviations


def current_season(today=None):
    today = today or datetime.now(timezone.utc).date()
    return today.year + 1 if today.month >= 8 else today.year


def fetch(tag, name):
    """a release file, or a copy saved next to this script (for testing)"""
    if os.path.exists(name):
        return pd.read_csv(name, low_memory=False)
    with urllib.request.urlopen(f"{REL}/{tag}/{name}", timeout=180) as r:
        return pd.read_csv(io.BytesIO(r.read()), low_memory=False)


def main():
    season = int(sys.argv[1]) if len(sys.argv) > 1 else current_season()
    seasons = [season - 1, season]
    frames = []
    for y in seasons:
        try:
            frames.append(fetch("espn_nba_player_boxscores", f"player_box_{y}.csv")); print(f"box scores {y}: {len(frames[-1])} rows")
        except Exception as e:
            print(f"no box scores for {y} ({e})")
    if not frames:
        print("no box scores at all; leaving files as they are"); return
    box = pd.concat(frames, ignore_index=True)
    box = box[box["season_type"].isin(TYPES) & box["team_abbreviation"].isin(NBA30) & box["opponent_team_abbreviation"].isin(NBA30)]   # no All-Star games
    played = box[(box["did_not_play"] == False) & box["minutes"].notna() & (box["minutes"] > 0)].copy()

    # teams and games
    teams = sorted(set(box["team_abbreviation"].dropna()) | set(box["opponent_team_abbreviation"].dropna()))
    ti = {t: i for i, t in enumerate(teams)}
    colors = {}
    for r in box.drop_duplicates("team_abbreviation", keep="last").itertuples():
        c = str(r.team_color or "")
        if re.fullmatch(r"[0-9a-fA-F]{6}", c): colors[r.team_abbreviation] = "#" + c
    names = {r.team_abbreviation: r.team_display_name for r in box.drop_duplicates("team_abbreviation", keep="last").itertuples()}
    day0 = pd.Timestamp(f"{seasons[0] - 1}-08-01")
    games = {}
    for g in box.drop_duplicates(["game_id", "team_abbreviation"]).itertuples():
        e = games.setdefault(str(g.game_id), [int((pd.Timestamp(g.game_date) - day0).days), None, None, None, None,
                                              int(g.season), TYPES.get(int(g.season_type), 0)])
        if g.home_away == "home": e[1], e[3] = ti[g.team_abbreviation], int(g.team_score) if pd.notna(g.team_score) else None
        else: e[2], e[4] = ti[g.team_abbreviation], int(g.team_score) if pd.notna(g.team_score) else None
    games = {k: v for k, v in games.items() if v[1] is not None and v[2] is not None}

    # players: one columnar log per player, oldest first
    played = played[played["game_id"].astype(str).isin(games)]
    played = played.sort_values(["athlete_id", "game_date", "game_id"])
    players = []
    for pid, g in played.groupby("athlete_id"):
        last = g.iloc[-1]
        log = {"g": [str(x) for x in g["game_id"]], "t": [ti[x] for x in g["team_abbreviation"]],
               "st": [1 if x else 0 for x in g["starter"]]}
        for k in STATS:
            v = g[COLS[k]].fillna(0)
            log[k] = [int(round(x)) for x in v]
        p = {"id": str(int(pid)), "n": last["athlete_display_name"], "pos": POS.get(str(last["athlete_position_abbreviation"]), "F"),
             "t": last["team_abbreviation"], "j": str(int(float(last["athlete_jersey"]))) if pd.notna(last["athlete_jersey"]) and str(last["athlete_jersey"]).replace(".0", "").isdigit() else "", "L": log}
        hs = last.get("athlete_headshot_href")
        if isinstance(hs, str) and hs.startswith("http"): p["hs"] = hs
        players.append(p)
    # who sat with a listed reason in each game (injury / rest notes on the with/without filter)
    dnp = box[(box["did_not_play"] == True) & box["game_id"].astype(str).isin(games)]
    sat = {}
    for r in dnp.itertuples():
        if isinstance(r.reason, str) and r.reason.upper() != "COACH'S DECISION":
            sat.setdefault(str(int(r.athlete_id)), {})[str(r.game_id)] = r.reason.title()[:40]

    out = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "season": season, "seasons": seasons,
           "day0": day0.strftime("%Y-%m-%d"), "teams": teams, "colors": colors, "names": names, "games": games, "players": players, "sat": sat}
    os.makedirs("nba", exist_ok=True)
    json.dump(out, open("nba/players.json", "w"), separators=(",", ":"))
    print(f"wrote nba/players.json: {len(players)} players, {len(games)} games, {os.path.getsize('nba/players.json') // 1024} KB")

    # schedule: the next 7 days
    try:
        sc = fetch("espn_nba_schedules", f"nba_schedule_{season}.csv")
        now = datetime.now(timezone.utc)
        up = []
        for r in sc.itertuples():
            try: t = pd.Timestamp(r.date).tz_convert("UTC") if pd.Timestamp(r.date).tzinfo else pd.Timestamp(r.date).tz_localize("UTC")
            except Exception: continue
            if now - timedelta(hours=6) <= t <= now + timedelta(days=7) and int(r.season_type) in TYPES:
                up.append({"id": str(r.game_id), "tip": t.strftime("%Y-%m-%dT%H:%MZ"), "home": r.home_abbreviation, "away": r.away_abbreviation,
                           "done": bool(r.status_type_completed)})
        up.sort(key=lambda x: x["tip"])
        json.dump({"updated": out["updated"], "games": up}, open("nba/schedule.json", "w"), separators=(",", ":"))
        print(f"wrote nba/schedule.json: {len(up)} games in the next 7 days")
    except Exception as e:
        print(f"schedule not updated ({e})")


if __name__ == "__main__":
    main()
