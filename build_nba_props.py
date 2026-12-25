"""
build_nba_props.py  v3 (Prop Board NBA, 2026-12-25)
Saves clean NBA player prop lines from PropLine (same key and client as NFL props):
  nba/props.json - latest lines for games in the next 36 hours, keyed by PropLine event id (eid)
                   with clean sharp-weighted power-devig fair odds, book depth, hold, main lines,
                   and alt ladders. Preserves valid prior data on API errors.
  nba/lines.json - open/close history (kept 75 days for CLV grading) PLUS per-book
                   change history (kept 2 days) powering "Lagging" and "Just moved" tags.
Needs PROPLINE_API_KEY. pip install propline
"""
import datetime as dt
import json
import os
import re
import statistics as stats
import sys
import unicodedata
from propline import PropLine

SPORT = "basketball_nba"
MARKETS = {
    "player_points": "pts", "player_rebounds": "reb", "player_assists": "ast", "player_threes": "fg3",
    "player_steals": "stl", "player_blocks": "blk", "player_turnovers": "tov",
    "player_points_rebounds": "pr", "player_points_assists": "pa", "player_rebounds_assists": "ra",
    "player_points_rebounds_assists": "pra", "player_double_double": "dd", "player_triple_double": "tdbl",
}
ALT_MARKETS = {f"{k}_alternate": v for k, v in MARKETS.items() if v in {"pts", "reb", "ast", "fg3", "pra"}}
US_ALT_BOOKS = {"FanDuel", "DraftKings", "BetMGM", "Caesars", "Fanatics", "BetRivers", "ESPN BET", "theScore Bet", "Hard Rock Bet", "bet365"}
YES_NO = {"dd", "tdbl"}
SKIP_BOOKS = {"prizepicks", "sleeper", "dabble", "underdog", "parlayplay", "betr", "draftkings_pick6"}
SKIP_TITLE_RE = re.compile(r"prizepicks|underdog|sleeper|dabble|\bbetr\b|parlayplay|pick\s*6", re.I)

TEAMS = {
    "Atlanta Hawks": "ATL", "Brooklyn Nets": "BKN", "Boston Celtics": "BOS", "Charlotte Hornets": "CHA", "Chicago Bulls": "CHI",
    "Cleveland Cavaliers": "CLE", "Dallas Mavericks": "DAL", "Denver Nuggets": "DEN", "Detroit Pistons": "DET",
    "Golden State Warriors": "GS", "Houston Rockets": "HOU", "Indiana Pacers": "IND", "Los Angeles Clippers": "LAC",
    "LA Clippers": "LAC", "Los Angeles Lakers": "LAL", "Memphis Grizzlies": "MEM", "Miami Heat": "MIA", "Milwaukee Bucks": "MIL",
    "Minnesota Timberwolves": "MIN", "New Orleans Pelicans": "NO", "New York Knicks": "NY", "Oklahoma City Thunder": "OKC",
    "Orlando Magic": "ORL", "Philadelphia 76ers": "PHI", "Phoenix Suns": "PHX", "Portland Trail Blazers": "POR",
    "San Antonio Spurs": "SA", "Sacramento Kings": "SAC", "Toronto Raptors": "TOR", "Utah Jazz": "UTAH", "Washington Wizards": "WSH",
}

ALIASES = {
    "edrice adebayo": "bam adebayo",
    "guilherme santos": "gui santos",
    "valdez edgecombe": "vj edgecombe",
    "cam johnson": "cameron johnson",
    "nic claxton": "nicolas claxton",
    "herb jones": "herbert jones",
    "moe wagner": "moritz wagner",
    "alex sarr": "alexandre sarr",
    "bub carrington": "carlton carrington",
    "gg jackson": "gregory jackson",
    "nahshon hyland": "bones hyland",
    "aday mara gomez": "aday mara",
    "ron holland": "ronald holland",
    "kenyon martin": "kj martin",
}
KEEP_DAYS = 75


def norm(n):
    n = unicodedata.normalize("NFKD", n or "").encode("ascii", "ignore").decode("ascii")
    n = n.lower().replace("-", " ")
    n = re.sub(r"\b([a-z])\.\s*([a-z])\.\b", r"\1\2", n)
    n = re.sub(r"[.'’]", "", n)
    n = re.sub(r"\b([a-z])\s+([a-z])\b", r"\1\2", n)
    n = re.sub(r"\b(jr|sr|ii|iii|iv|v)\b", "", n)
    n = re.sub(r"\s+", " ", n).strip()
    return ALIASES.get(n, n)


def implied(a):
    return 100 / (a + 100) if a > 0 else -a / (-a + 100)


def valid_price(a):
    return isinstance(a, (int, float)) and not isinstance(a, bool) and abs(a) >= 100 and -1500 <= a <= 2500


def market_hold(o, u):
    return 1.0 - 1.0 / (implied(o) + implied(u))


def valid_two_sided(o, u):
    if not (valid_price(o) and valid_price(u)):
        return False
    return -0.03 <= market_hold(o, u) <= 0.12


def power_devig(o, u):
    a, b = implied(o), implied(u)
    if a + b <= 1.0:
        return a / (a + b)
    lo, hi = 1.0, 8.0
    for _ in range(36):
        k = (lo + hi) / 2.0
        if (a ** k + b ** k) > 1.0:
            lo = k
        else:
            hi = k
    return a ** ((lo + hi) / 2.0)


def book_weight(title):
    s = (title or "").lower()
    if re.search(r"pinnacle|circa", s):
        return 3.0
    if re.search(r"fanduel|caesars|william hill|draftkings|novig|polymarket|kalshi", s):
        return 2.0
    if "prophet" in s:
        return 1.5
    return 1.0


def when(s):
    d = dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)


def load(path, default):
    try:
        return json.load(open(path, encoding="utf-8"))
    except FileNotFoundError:
        return default


def atomic_dump(obj, path):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, separators=(",", ":"))
    os.replace(tmp, path)


def build_resolver(players):
    """Strictly team-scoped NBA player resolver.
    Matches exact normalized names, diacritics, spaced initials, explicit aliases,
    and unique abbreviated/prefix names ('S. Gilgeous-Alexander', 'Bennet Stirtz')
    ONLY among players on the two participating teams — never conflating siblings
    or conflicting first names (e.g. Thanasis vs Giannis Antetokounmpo)."""
    by_exact = {}
    by_team = {}
    for p in players:
        pid, nm, tm = p["id"], p["n"], p["t"]
        nn = norm(nm)
        by_exact.setdefault(nn, []).append((pid, tm, nm))
        by_team.setdefault(tm, []).append((pid, nn, nm))

    def resolve(raw_name, teams):
        nn = norm(raw_name)
        c = [x for x in by_exact.get(nn, []) if x[1] in teams]
        if len(c) == 1:
            return c[0][0], c[0][2]
        # Team-scoped match for abbreviated/prefix names ONLY when first name is compatible
        parts = nn.split()
        if len(parts) >= 2:
            first, last_tokens = parts[0], parts[1:]
            last = " ".join(last_tokens)
            pool = [x for t in teams for x in by_team.get(t, [])]
            hits = []
            for pid, pnn, pnm in pool:
                pp = pnn.split()
                if len(pp) < 2:
                    continue
                p_last = " ".join(pp[1:])
                if p_last == last or pp[-1] == parts[-1]:
                    # Compatible first name: exact initial ("g" vs "giannis"), prefix ("cam" vs "cameron"),
                    # or minor spelling variant sharing first 4 chars ("bennet" vs "bennett")
                    if (len(first) == 1 and pp[0][0] == first) or pp[0].startswith(first) or first.startswith(pp[0]):
                        hits.append((pid, pnm))
                    elif len(first) >= 4 and len(pp[0]) >= 4 and first[:4] == pp[0][:4]:
                        hits.append((pid, pnm))
            if len(hits) == 1:
                return hits[0]
        return None, raw_name

    return resolve


def main():
    now = dt.datetime.now(dt.timezone.utc)
    min_age = float(os.environ.get("MIN_AGE_HOURS") or 0)
    prev = {}
    try:
        prev = load("nba/props.json", {})
    except Exception:
        prev = {}
    if min_age and prev.get("updated"):
        try:
            last = when(prev["updated"])
            if (now - last).total_seconds() < min_age * 3600:
                print("nba/props.json is fresh; backup run not needed")
                return
        except Exception:
            pass
    client = PropLine(os.environ["PROPLINE_API_KEY"])

    players = load("nba/players.json", {}).get("players", [])
    resolve = build_resolver(players)

    events = [e for e in client.get_events(SPORT) if now < when(e["commence_time"]) < now + dt.timedelta(hours=36)]
    games, props = [], {}
    dropped_bad = 0
    succeeded_eids, failed_eids = set(), set()
    alt_supported = True  # only disabled on confirmed API error for alternate markets

    def absorb_odds(odds, mkt_map, teams, label, tip, eid, is_alt_call=False):
        nonlocal dropped_bad
        us_alt_seen = 0
        for bk in odds.get("bookmakers", []):
            title = bk.get("title", bk["key"])
            if bk["key"] in SKIP_BOOKS or SKIP_TITLE_RE.search(title or ""):
                continue
            for m in bk.get("markets", []):
                mk = mkt_map.get(m.get("key"))
                if not mk or m.get("period"):
                    continue
                is_alt = is_alt_call or m.get("line_type") == "alternate"
                # Group outcomes by (player, point) first so corrupt two-sided pairs are rejected atomically
                grouped = {}
                for o in m.get("outcomes", []):
                    if o.get("dfs_odds_type") not in (None, "standard"):
                        continue
                    if o.get("payout_multiplier") not in (None, 1.0):
                        continue
                    price, point, side = o.get("price"), o.get("point"), (o.get("name") or "").lower()
                    desc = o.get("description") or ""
                    if mk in YES_NO:
                        point = 0.5
                        desc = desc or o.get("name") or ""
                        side = "under" if side in ("no", "under") else "over"
                    elif side not in ("over", "under") or point is None:
                        continue
                    raw_name = re.sub(r"\s*\(.*?\)", "", desc).strip()
                    if not raw_name:
                        continue
                    gkey = (raw_name, float(point))
                    grouped.setdefault(gkey, {})[side] = price

                for (raw_name, pt), sides in grouped.items():
                    has_o, has_u = "over" in sides, "under" in sides
                    po, pu = sides.get("over"), sides.get("under")
                    # Reject corrupt two-sided quotes atomically (never keep a half-broken placeholder)
                    if has_o and has_u:
                        if not valid_two_sided(po, pu):
                            dropped_bad += 1
                            continue
                    else:
                        if has_o and not valid_price(po):
                            dropped_bad += 1
                            continue
                        if has_u and not valid_price(pu):
                            dropped_bad += 1
                            continue
                    pid, canon_name = resolve(raw_name, teams)
                    pk = pid or norm(raw_name)
                    # Key by (pk, mk, eid) so repeated matchups in 36h NEVER collide!
                    pkey = (pk, mk, eid)
                    r = props.setdefault(pkey, {"eid": eid, "pk": pk, "pid": pid, "n": canon_name, "m": mk, "g": label, "tip": tip, "b": {}})
                    b = r["b"].setdefault(title, {"lines": {}, "alt": set()})
                    existed = pt in b["lines"]
                    slot = b["lines"].setdefault(pt, [None, None])
                    if has_o and (not is_alt_call or slot[0] is None):
                        slot[0] = int(po)
                    if has_u and (not is_alt_call or slot[1] is None):
                        slot[1] = int(pu)
                    if is_alt:
                        if not existed or pt in b["alt"]:
                            b["alt"].add(pt)
                        if title in US_ALT_BOOKS:
                            us_alt_seen += 1
        return us_alt_seen

    for e in events:
        away, home = TEAMS.get(e["away_team"], e["away_team"]), TEAMS.get(e["home_team"], e["home_team"])
        label, tip, eid = f"{away} @ {home}", e["commence_time"], str(e["id"])
        teams = (away, home)
        games.append({"id": eid, "label": label, "tip": tip})
        try:
            odds = client.get_odds(SPORT, event_id=eid, markets=list(MARKETS))
        except Exception as err:
            print(f"skipped {label}: {err}")
            failed_eids.add(eid)
            continue
        succeeded_eids.add(eid)
        us_alt = absorb_odds(odds, MARKETS, teams, label, tip, eid, is_alt_call=False)
        # Only request separate alternates if regular call had no US-book alt ladders and quota allows
        q = client.last_quota
        quota_ok = not q or (q.limit - q.used) > max(15, len(events) * 2)
        if not us_alt and alt_supported and quota_ok:
            try:
                absorb_odds(client.get_odds(SPORT, event_id=eid, markets=list(ALT_MARKETS)), ALT_MARKETS, teams, label, tip, eid, is_alt_call=True)
            except Exception as err:
                print(f"NBA alternate markets unavailable ({err})")
                alt_supported = False

    # Never overwrite good data with an empty slate if every event call failed!
    if events and not succeeded_eids:
        print(f"ERROR: all {len(events)} NBA odds calls failed; preserving existing nba/props.json")
        sys.exit(1)

    rows = []
    for _, r in props.items():
        main, clean_alt = {}, {}
        for book, bd in r["b"].items():
            lines_map, alt_set = bd["lines"], bd["alt"]
            good = {pt: v for pt, v in lines_map.items() if (v[0] is None or v[1] is None) or valid_two_sided(v[0], v[1])}
            if not good:
                continue
            # Prefer designated main lines over alternates
            mains = {pt: v for pt, v in good.items() if pt not in alt_set} or good
            best = min(
                mains.items(),
                key=lambda kv: (0 if valid_two_sided(kv[1][0], kv[1][1]) else 1,
                                abs(implied(kv[1][0]) - implied(kv[1][1])) if valid_two_sided(kv[1][0], kv[1][1]) else 9),
            )
            main[book] = [best[0], best[1][0], best[1][1]]
            clean_alt[book] = sorted([[pt, v[0], v[1]] for pt, v in good.items()])
        if not main:
            continue

        two_books = [(bk, v) for bk, v in main.items() if valid_two_sided(v[1], v[2])]
        pool_for_line = two_books or list(main.items())
        cons = stats.median_low(sorted(v[0] for _, v in pool_for_line))
        clean_at = [(bk, v) for bk, v in two_books if v[0] == cons]
        if clean_at:
            ws = [book_weight(bk) for bk, _ in clean_at]
            ps = [power_devig(v[1], v[2]) for _, v in clean_at]
            holds = [market_hold(v[1], v[2]) for _, v in clean_at]
            fair = round(sum(w * p for w, p in zip(ws, ps)) / sum(ws), 4)
            med_hold = round(stats.median(holds), 4)
        else:
            fair, med_hold = None, None

        rows.append({
            "eid": r["eid"], "pk": r["pk"], "pid": r["pid"], "n": r["n"], "m": r["m"], "g": r["g"], "tip": r["tip"],
            "line": cons, "fair": fair, "n2": len(clean_at), "hold": med_hold,
            "main": main, "alt": clean_alt,
        })

    # Partial failure protection: retain still-upcoming rows from prior snapshot for failed event IDs
    if failed_eids and prev.get("props"):
        kept = [r for r in prev["props"] if str(r.get("eid") or "") in failed_eids and when(r["tip"]) > now]
        if kept:
            rows.extend(kept)
            print(f"preserved {len(kept)} prior props for {len(failed_eids)} failed game(s)")

    os.makedirs("nba", exist_ok=True)
    atomic_dump({"updated": now.isoformat(timespec="seconds"), "games": games, "props": rows}, "nba/props.json")

    # History: open/close keyed by pk|market|eid (75 days) + per-book movement (2 days)
    hist = load("nba/lines.json", {"props": {}, "books": {}})
    hist.setdefault("props", {})
    hist.setdefault("books", {})
    stamp = now.isoformat(timespec="minutes")
    bk_chg = 0

    for r in rows:
        ev_key = f'{r["pk"]}|{r["m"]}|{r["eid"]}'
        h = hist["props"].get(ev_key)
        if h and when(h["tip"]) <= now:
            continue
        if not h:
            h = hist["props"][ev_key] = {
                "eid": r["eid"], "pk": r["pk"], "pid": r["pid"], "n": r["n"], "m": r["m"], "g": r["g"], "tip": r["tip"],
                "open": r["main"], "oline": r["line"], "ofair": r["fair"], "ts": stamp,
            }
        h["close"], h["cline"], h["cfair"], h["tip"] = r["main"], r["line"], r["fair"], r["tip"]

        bh = hist["books"].setdefault(ev_key, {})
        for title, v in r["main"].items():
            pt = [v[0], v[1], v[2]]
            arr = bh.setdefault(title, [])
            if not arr or arr[-1][1:] != pt:
                arr.append([stamp, pt[0], pt[1], pt[2]])
                bk_chg += 1
                if len(arr) > 10:
                    del arr[1 : len(arr) - 9]

    cutoff = now - dt.timedelta(days=KEEP_DAYS)
    bk_cutoff = now - dt.timedelta(days=2)
    hist["props"] = {k: v for k, v in hist["props"].items() if v.get("tip") and when(v["tip"]) > cutoff}
    # Prune books entries whose corresponding prop tip is older than 2 days (or legacy tip-suffixed keys)
    valid_bk = {}
    for k, v in hist["books"].items():
        pr_h = hist["props"].get(k)
        if pr_h and when(pr_h["tip"]) > bk_cutoff:
            valid_bk[k] = v
        else:
            tail = k.rsplit("|", 1)[-1]
            if "T" in tail:
                try:
                    if when(tail) > bk_cutoff:
                        valid_bk[k] = v
                except Exception:
                    pass
    hist["books"] = valid_bk
    hist["updated"] = now.isoformat(timespec="seconds")
    atomic_dump(hist, "nba/lines.json")

    q = client.last_quota
    print(f"saved {len(rows)} NBA props from {len(succeeded_eids)}/{len(events)} games (dropped {dropped_bad} bad quotes); "
          f"history {len(hist['props'])} rows, {bk_chg} book moves"
          + (f" ({q.used}/{q.limit} requests used today)" if q else ""))
    unmatched = sorted({r["n"] for r in rows if not r["pid"]})
    if unmatched:
        print(f"no ESPN id for ({len(unmatched)}):", unmatched[:15])


if __name__ == "__main__":
    main()
