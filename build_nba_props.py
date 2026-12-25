"""
build_nba_props.py  v1 (Prop Board NBA, 2026-10-27)
Saves NBA player prop lines from PropLine (same key and client as the NFL props) so the record has history
the day the NBA board turns on. The app doesn't show these yet.
  nba/props.json - the latest lines for games in the next 36 hours: every book, main and alternate lines
  nba/lines.json - one row per player, market and game: each book's main line when we first saw it ("open")
                   and its last line before tip-off ("close", locked at tip). Kept 75 days. This is what picks
                   are graded and the model calibrated against later.
Needs the PROPLINE_API_KEY environment variable (a GitHub secret). pip install propline
"""
import json, os, re, datetime as dt
from propline import PropLine

SPORT = "basketball_nba"
MARKETS = {
    "player_points": "pts", "player_rebounds": "reb", "player_assists": "ast", "player_threes": "fg3",
    "player_steals": "stl", "player_blocks": "blk", "player_turnovers": "tov",
    "player_points_rebounds": "pr", "player_points_assists": "pa", "player_rebounds_assists": "ra",
    "player_points_rebounds_assists": "pra", "player_double_double": "dd", "player_triple_double": "tdbl",
}
YES_NO = {"dd", "tdbl"}
SKIP_BOOKS = {"prizepicks", "sleeper", "dabble", "underdog", "parlayplay", "betr", "draftkings_pick6"}
SKIP_TITLE_RE = re.compile(r"prizepicks|underdog|sleeper|dabble|\bbetr\b|parlayplay|pick\s*6", re.I)
TEAMS = {   # PropLine / odds-feed names -> ESPN abbreviations used in nba/players.json
    "Atlanta Hawks": "ATL", "Brooklyn Nets": "BKN", "Boston Celtics": "BOS", "Charlotte Hornets": "CHA", "Chicago Bulls": "CHI",
    "Cleveland Cavaliers": "CLE", "Dallas Mavericks": "DAL", "Denver Nuggets": "DEN", "Detroit Pistons": "DET",
    "Golden State Warriors": "GS", "Houston Rockets": "HOU", "Indiana Pacers": "IND", "Los Angeles Clippers": "LAC",
    "LA Clippers": "LAC", "Los Angeles Lakers": "LAL", "Memphis Grizzlies": "MEM", "Miami Heat": "MIA", "Milwaukee Bucks": "MIL",
    "Minnesota Timberwolves": "MIN", "New Orleans Pelicans": "NO", "New York Knicks": "NY", "Oklahoma City Thunder": "OKC",
    "Orlando Magic": "ORL", "Philadelphia 76ers": "PHI", "Phoenix Suns": "PHX", "Portland Trail Blazers": "POR",
    "San Antonio Spurs": "SA", "Sacramento Kings": "SAC", "Toronto Raptors": "TOR", "Utah Jazz": "UTAH", "Washington Wizards": "WSH"}
KEEP_DAYS = 75


def norm(n):
    n = (n or "").lower().replace("-", " ")
    n = re.sub(r"[.'’]", "", n)
    n = re.sub(r"\b(jr|sr|ii|iii|iv|v)\b", "", n)
    return re.sub(r"\s+", " ", n).strip()


def implied(a): return 100 / (a + 100) if a > 0 else -a / (-a + 100)
def when(s): return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
def load(path, default):
    try: return json.load(open(path))
    except Exception: return default


def main():
    now = dt.datetime.now(dt.timezone.utc)
    min_age = float(os.environ.get("MIN_AGE_HOURS") or 0)       # backup runs: only act if the regular run didn't
    if min_age:
        try:
            last = dt.datetime.fromisoformat(load("nba/props.json", {})["updated"])
            if (now - last).total_seconds() < min_age * 3600:
                print("nba/props.json is fresh; backup run not needed"); return
        except Exception:
            pass
    client = PropLine(os.environ["PROPLINE_API_KEY"])

    ids = {}       # normalized name -> [(espn id, team)]
    for p in load("nba/players.json", {}).get("players", []):
        ids.setdefault(norm(p["n"]), []).append((p["id"], p["t"]))

    events = [e for e in client.get_events(SPORT) if now < when(e["commence_time"]) < now + dt.timedelta(hours=36)]
    games, props = [], {}
    for e in events:
        away, home = TEAMS.get(e["away_team"], e["away_team"]), TEAMS.get(e["home_team"], e["home_team"])
        label, tip = f"{away} @ {home}", e["commence_time"]
        games.append({"id": e["id"], "label": label, "tip": tip})
        try:
            odds = client.get_odds(SPORT, event_id=e["id"], markets=list(MARKETS))
        except Exception as err:
            print(f"skipped {label}: {err}"); continue
        for bk in odds.get("bookmakers", []):
            title = bk.get("title", bk["key"])
            if bk["key"] in SKIP_BOOKS or SKIP_TITLE_RE.search(title or ""): continue
            for m in bk.get("markets", []):
                mk = MARKETS.get(m.get("key"))
                if not mk or m.get("period"): continue
                for o in m.get("outcomes", []):
                    if o.get("dfs_odds_type") not in (None, "standard"): continue
                    if o.get("payout_multiplier") not in (None, 1.0): continue
                    price, point, side = o.get("price"), o.get("point"), (o.get("name") or "").lower()
                    desc = o.get("description") or ""
                    if price is None or price == 0 or not (-1500 <= price <= 2500): continue
                    if mk in YES_NO:
                        point = .5; desc = desc or o.get("name") or ""
                        side = "under" if side in ("no", "under") else "over"
                    elif side not in ("over", "under") or point is None:
                        continue
                    name = re.sub(r"\s*\(.*?\)", "", desc).strip()
                    r = props.setdefault((norm(name), mk, label), {"n": name, "m": mk, "g": label, "tip": tip, "b": {}})
                    b = r["b"].setdefault(title, {})
                    b.setdefault(float(point), [None, None])[0 if side == "over" else 1] = int(price)

    # attach ESPN ids and pick each book's main line (closest to a coin flip), dropping broken/placeholder quotes
    def clean_pair(v):
        o, u = v
        if o is None or u is None: return False
        hold = 1.0 - 1.0 / (implied(o) + implied(u))
        return -0.03 <= hold <= 0.12

    rows = []
    for (nn, mk, label), r in props.items():
        teams = label.split(" @ ")
        c = ids.get(nn, [])
        pid = next((i for i, t in c if t in teams), c[0][0] if c else None)
        main, clean_alt = {}, {}
        for book, lines in r["b"].items():
            good = {pt: v for pt, v in lines.items() if (v[0] is None or v[1] is None) or clean_pair(v)}
            if not good: continue
            best = min(good.items(), key=lambda kv: (0 if clean_pair(kv[1]) else 1, abs(implied(kv[1][0]) - implied(kv[1][1])) if clean_pair(kv[1]) else 9))
            main[book] = [best[0]] + best[1]
            clean_alt[book] = sorted([[pt] + v for pt, v in good.items()])
        if not main: continue
        rows.append({"pid": pid, "n": r["n"], "m": mk, "g": label, "tip": r["tip"], "main": main, "alt": clean_alt})
    os.makedirs("nba", exist_ok=True)
    json.dump({"updated": now.isoformat(timespec="seconds"), "games": games, "props": rows}, open("nba/props.json", "w"), separators=(",", ":"))

    # history: open = first sighting, close = last sighting before tip (locked once the game starts)
    hist = load("nba/lines.json", {"props": {}})
    for r in rows:
        k = f'{r["pid"] or norm(r["n"])}|{r["m"]}|{r["tip"][:10]}'
        h = hist["props"].get(k)
        if h and when(h["tip"]) <= now: continue
        if not h:
            h = hist["props"][k] = {"pid": r["pid"], "n": r["n"], "m": r["m"], "g": r["g"], "tip": r["tip"], "open": r["main"], "ts": now.isoformat(timespec="minutes")}
        h["close"], h["tip"] = r["main"], r["tip"]
    cutoff = now - dt.timedelta(days=KEEP_DAYS)
    hist["props"] = {k: v for k, v in hist["props"].items() if when(v["tip"]) > cutoff}
    hist["updated"] = now.isoformat(timespec="seconds")
    json.dump(hist, open("nba/lines.json", "w"), separators=(",", ":"))
    q = client.last_quota
    print(f"saved {len(rows)} NBA props from {len(games)} games; history {len(hist['props'])} rows"
          + (f" ({q.used}/{q.limit} requests used today)" if q else ""))
    unmatched = sorted({r["n"] for r in rows if not r["pid"]})
    if unmatched: print("no ESPN id for:", unmatched[:15])


if __name__ == "__main__":
    main()
