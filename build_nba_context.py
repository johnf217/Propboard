"""
build_nba_context.py  v2 (Prop Board NBA, 2026-12-25)
Writes nba/context.json: consensus spreads, totals, and implied team totals for upcoming NBA games
from PropLine (1 API call, uses PROPLINE_API_KEY). Pregame numbers only: once a game tips off, its last pregame row is kept and
live in-game lines are ignored. Keyed by event id (games[eid]) and matchup
label (byLabel["AWAY @ HOME"]). Preserves previous file on API failure.
"""
import datetime as dt
import json
import os
import statistics as stats

SPORT = "basketball_nba"
SKIP_BOOKS = {"prizepicks", "sleeper", "dabble", "underdog", "parlayplay", "betr", "draftkings_pick6"}
TEAMS = {
    "Atlanta Hawks": "ATL", "Brooklyn Nets": "BKN", "Boston Celtics": "BOS", "Charlotte Hornets": "CHA", "Chicago Bulls": "CHI",
    "Cleveland Cavaliers": "CLE", "Dallas Mavericks": "DAL", "Denver Nuggets": "DEN", "Detroit Pistons": "DET",
    "Golden State Warriors": "GS", "Houston Rockets": "HOU", "Indiana Pacers": "IND", "Los Angeles Clippers": "LAC",
    "LA Clippers": "LAC", "Los Angeles Lakers": "LAL", "Memphis Grizzlies": "MEM", "Miami Heat": "MIA", "Milwaukee Bucks": "MIL",
    "Minnesota Timberwolves": "MIN", "New Orleans Pelicans": "NO", "New York Knicks": "NY", "Oklahoma City Thunder": "OKC",
    "Orlando Magic": "ORL", "Philadelphia 76ers": "PHI", "Phoenix Suns": "PHX", "Portland Trail Blazers": "POR",
    "San Antonio Spurs": "SA", "Sacramento Kings": "SAC", "Toronto Raptors": "TOR", "Utah Jazz": "UTAH", "Washington Wizards": "WSH",
}


def when(s):
    d = dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)


def pregame_kept(now):
    """Rows from the last file for games that tipped off in the past 12 hours, if they were saved before tip-off."""
    try:
        old = json.load(open("nba/context.json", encoding="utf-8")).get("games", {})
    except Exception:
        return {}
    keep = {}
    for eid, r in old.items():
        try:
            tip, asof = when(r["tip"]), when(r["asof"])
        except Exception:
            continue
        if asof <= tip <= now < tip + dt.timedelta(hours=12):
            keep[eid] = r
    return keep


def main():
    key = os.environ.get("PROPLINE_API_KEY")
    if not key:
        print("no PROPLINE_API_KEY; skipping nba/context.json")
        return
    min_age = float(os.environ.get("MIN_AGE_HOURS") or 0)
    now = dt.datetime.now(dt.timezone.utc)
    if min_age:
        try:
            last = dt.datetime.fromisoformat(json.load(open("nba/context.json", encoding="utf-8"))["updated"].replace("Z", "+00:00"))
            if (now - last).total_seconds() < min_age * 3600:
                print("nba/context.json is fresh; backup run not needed")
                return
        except Exception:
            pass

    from propline import PropLine
    client = PropLine(key)
    try:
        res = client.get_odds(SPORT, markets=["spreads", "totals"])
    except Exception as e:
        print("NBA game lines failed (keeping previous file):", e)
        return
    events = res if isinstance(res, list) else (res.get("events") or res.get("data") or [res])
    by_eid, by_label = pregame_kept(now), {}
    for r in by_eid.values():
        by_label[r["label"]] = r
    fresh = 0
    for ev in events:
        if not isinstance(ev, dict):
            continue
        away = TEAMS.get(ev.get("away_team"))
        home = TEAMS.get(ev.get("home_team"))
        if not away or not home:
            continue
        if not ev.get("commence_time") or when(ev["commence_time"]) <= now:
            continue  # started: these are live in-game lines
        sp, tot = [], []
        for bk in ev.get("bookmakers", []):
            if bk.get("key") in SKIP_BOOKS:
                continue
            for m in bk.get("markets", []):
                if m.get("period") or m.get("line_type") not in (None, "main"):
                    continue
                if m.get("key") == "spreads":
                    for o in m.get("outcomes", []):
                        if TEAMS.get(o.get("name")) == home and o.get("point") is not None:
                            sp.append(float(o["point"]))
                elif m.get("key") == "totals" and not m.get("team"):
                    for o in m.get("outcomes", []):
                        if str(o.get("name", "")).lower() == "over" and o.get("point") is not None:
                            tot.append(float(o["point"]))
        label = f"{away} @ {home}"
        row = {"label": label, "tip": ev.get("commence_time"), "asof": now.isoformat(timespec="seconds")}
        if sp:
            row["spread_home"] = round(stats.median(sp), 1)
        if tot:
            row["total"] = round(stats.median(tot), 1)
        if "spread_home" in row and "total" in row:
            row["tt_home"] = round((row["total"] - row["spread_home"]) / 2, 1)
            row["tt_away"] = round((row["total"] + row["spread_home"]) / 2, 1)
        if len(row) > 3:
            fresh += 1
            eid = str(ev.get("id") or label)
            by_eid[eid] = row
            # Keep earliest upcoming game for label fallback
            if label not in by_label or (row["tip"] or "") < (by_label[label].get("tip") or ""):
                by_label[label] = row

    if not fresh:
        print("no pregame NBA lines returned; keeping previous nba/context.json")
        return

    os.makedirs("nba", exist_ok=True)
    tmp = "nba/context.json.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"updated": now.isoformat(timespec="seconds"), "games": by_eid, "byLabel": by_label}, f, separators=(",", ":"))
    os.replace(tmp, "nba/context.json")
    print(f"wrote nba/context.json: {fresh} upcoming games, {len(by_eid) - fresh} started games kept at their pregame lines")


if __name__ == "__main__":
    main()
