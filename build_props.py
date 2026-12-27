"""
Build props.json for Prop Board from PropLine NFL player props.

Needs the PROPLINE_API_KEY environment variable (a GitHub secret in the workflow).
Reads player_logs.json (if present) to link each prop to its nflverse game log.
"""
import json, os, re, statistics as stats, datetime as dt
from propline import PropLine

SPORT = "football_nfl"
MARKETS = {
    "player_pass_yds": "pass_yds",
    "player_pass_tds": "pass_td",
    "player_rush_yds": "rush_yds",
    "player_reception_yds": "rec_yds",
    "player_receptions": "rec",
    "player_anytime_td": "atd",
}
# alternate-line markets, asked for separately when the regular call returns main lines only
ALT_MARKETS = {f"{k}_alternate": v for k, v in MARKETS.items() if v != "atd"}
# books whose alt ladders are saved to alts.json (the big US sportsbooks the app shows)
ALT_BOOKS = {"FanDuel", "DraftKings", "BetMGM", "Caesars", "Fanatics", "BetRivers", "ESPN BET", "theScore Bet", "Hard Rock Bet", "bet365"}
# DFS pick'em apps use fake even-money prices, so they'd skew the math
SKIP_BOOKS = {"prizepicks", "sleeper", "dabble", "underdog", "parlayplay", "betr", "draftkings_pick6"}
SKIP_TITLE_RE = re.compile(r"prizepicks|underdog|sleeper|dabble|\bbetr\b|parlayplay|pick\s*6", re.I)

TEAMS = {
    "Arizona Cardinals": "ARI", "Atlanta Falcons": "ATL", "Baltimore Ravens": "BAL", "Buffalo Bills": "BUF",
    "Carolina Panthers": "CAR", "Chicago Bears": "CHI", "Cincinnati Bengals": "CIN", "Cleveland Browns": "CLE",
    "Dallas Cowboys": "DAL", "Denver Broncos": "DEN", "Detroit Lions": "DET", "Green Bay Packers": "GB",
    "Houston Texans": "HOU", "Indianapolis Colts": "IND", "Jacksonville Jaguars": "JAX", "Kansas City Chiefs": "KC",
    "Las Vegas Raiders": "LV", "Los Angeles Chargers": "LAC", "Los Angeles Rams": "LA", "Miami Dolphins": "MIA",
    "Minnesota Vikings": "MIN", "New England Patriots": "NE", "New Orleans Saints": "NO", "New York Giants": "NYG",
    "New York Jets": "NYJ", "Philadelphia Eagles": "PHI", "Pittsburgh Steelers": "PIT", "San Francisco 49ers": "SF",
    "Seattle Seahawks": "SEA", "Tampa Bay Buccaneers": "TB", "Tennessee Titans": "TEN", "Washington Commanders": "WAS",
}


def norm(name):
    n = re.sub(r"\(.*?\)", "", name or "").lower()
    n = re.sub(r"[.'’]", "", n)
    n = re.sub(r"\b(jr|sr|ii|iii|iv|v)\b", "", n)
    return re.sub(r"\s+", " ", n).strip()


def implied(a):  # American odds -> implied probability
    return 100 / (a + 100) if a > 0 else -a / (-a + 100)


def profit(a):  # profit per 1 unit staked
    return a / 100 if a > 0 else 100 / -a


def valid_price(a):
    return isinstance(a, (int, float)) and not isinstance(a, bool) and abs(a) >= 100 and -1500 <= a <= 2500


def market_hold(o, u):
    return 1.0 - 1.0 / (implied(o) + implied(u))


def valid_two_sided(o, u):
    """Reject placeholder/dead orderbook quotes (e.g. ProphetX -25000/-25000 or extreme vig)."""
    if not (valid_price(o) and valid_price(u)):
        return False
    return -0.03 <= market_hold(o, u) <= 0.12


def power_devig(o, u):
    """Power-method no-vig probability for the over (corrects favorite-longshot bias)."""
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


def book_family(title):
    s = (title or "").lower().strip()
    if re.match(r"^(bet99|elabet|7bet|sportzino)$", s):
        return "altenar_clone"
    if re.match(r"^(betrivers|betparx|unibet|bally bet)$", s):
        return "kambi"
    if re.match(r"^(draftkings|courtside)$", s):
        return "dk_feed"
    if re.match(r"^(heritage sports|jazz sports)$", s):
        return "heritage_feed"
    if re.match(r"^(bovada|betonline)", s):
        return "bovada_feed"
    return s


def book_weight(title, hold=None):
    s = (title or "").lower()
    w = 1.0
    if re.search(r"pinnacle|circa", s):
        w = 3.0
    elif re.search(r"fanduel|caesars|william hill|draftkings|novig|polymarket|kalshi|prophetx|prophet", s):
        w = 2.0
    if hold is not None and hold > 0.075 and w <= 1.0:
        w = 0.5
    return w


def dedup_by_family(books):
    best = {}
    for x in books:
        fam = book_family(x["title"])
        h = market_hold(x["over"], x["under"]) if valid_two_sided(x["over"], x["under"]) else 1.0
        w = book_weight(x["title"], h)
        prev = best.get(fam)
        if prev is None or w > prev[0] or (w == prev[0] and h < prev[1]):
            best[fam] = (w, h, x)
    return [v[2] for v in best.values()]


def when(s):
    d = dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)


def absorb(raw, odds, label, kick, markets, eid="", alt=False):
    """adds one game's odds to raw; returns how many alternate-line prices it saw"""
    n_alt = 0
    for bk in odds.get("bookmakers", []):
        title = bk.get("title", bk["key"])
        if bk["key"] in SKIP_BOOKS or SKIP_TITLE_RE.search(title or ""):
            continue
        for m in bk.get("markets", []):
            mk = markets.get(m.get("key"))
            if not mk or m.get("period"):
                continue
            is_alt = alt or m.get("line_type") == "alternate"
            grouped = {}
            for o in m.get("outcomes", []):
                if o.get("dfs_odds_type") not in (None, "standard"):
                    continue
                pm = o.get("payout_multiplier")
                if pm is not None and pm != 1.0:
                    continue
                price, point = o.get("price"), o.get("point")
                side = (o.get("name") or "").lower()
                desc = o.get("description") or ""
                if mk == "atd":
                    point = 0.5
                    if not desc:
                        desc = o.get("name") or ""
                    side = "under" if side in ("no", "under") else "over"
                elif side not in ("over", "under") or point is None:
                    continue
                grouped.setdefault((desc, float(point)), {})[side] = price

            for (desc, pt), sides in grouped.items():
                has_o, has_u = "over" in sides, "under" in sides
                po, pu = sides.get("over"), sides.get("under")
                if has_o and has_u:
                    if not valid_two_sided(po, pu):
                        continue
                else:
                    if has_o and not valid_price(po):
                        continue
                    if has_u and not valid_price(pu):
                        continue
                team = re.search(r"\(([A-Z]{2,3})\)", desc)
                r = raw.setdefault((norm(desc), mk, eid), {
                    "eid": eid,
                    "name": re.sub(r"\s*\(.*?\)", "", desc).strip(),
                    "team": team.group(1) if team else None,
                    "game": label, "kick": kick, "books": {}})
                b = r["books"].setdefault(bk["key"], {"title": title, "lines": {}, "alt": set()})
                existed = pt in b["lines"]
                if has_o and not (alt and "over" in b["lines"].get(pt, {})):
                    b["lines"].setdefault(pt, {})["over"] = int(po)
                if has_u and not (alt and "under" in b["lines"].get(pt, {})):
                    b["lines"].setdefault(pt, {})["under"] = int(pu)
                if is_alt:
                    n_alt += 1
                    if not existed or pt in b["alt"]:
                        b["alt"].add(pt)
    return n_alt


def main():
    client = PropLine(os.environ["PROPLINE_API_KEY"])
    now = dt.datetime.now(dt.timezone.utc)

    # backup runs set MIN_AGE_HOURS so they only act when the regular run was skipped or never finished
    min_age = float(os.environ.get("MIN_AGE_HOURS") or 0)
    if min_age:
        try:
            last = dt.datetime.fromisoformat(json.load(open("props.json"))["updated"])
            if (now - last).total_seconds() < min_age * 3600:
                print(f"props.json is only {(now - last).total_seconds() / 3600:.1f} hours old; backup run not needed"); return
        except Exception:
            pass

    # link to nflverse ids
    lookup = {}
    try:
        with open("player_logs.json") as f:
            for p in json.load(f)["players"]:
                lookup.setdefault(norm(p["name"]), []).append(p)
    except FileNotFoundError:
        pass

    events = [e for e in client.get_events(SPORT)
              if now < when(e["commence_time"]) < now + dt.timedelta(days=7)]
    games, raw = [], {}
    alt_supported, alt_seen = True, 0
    succeeded_g, failed_g = set(), set()

    for e in events:
        away = TEAMS.get(e["away_team"], e["away_team"])
        home = TEAMS.get(e["home_team"], e["home_team"])
        label = f"{away} @ {home}"
        eid = str(e["id"])
        games.append({"id": eid, "label": label, "kick": e["commence_time"]})
        try:
            odds = client.get_odds(SPORT, event_id=eid, markets=list(MARKETS))
        except Exception as err:
            print(f"skipped {label}: {err}")
            failed_g.add(label)
            continue
        succeeded_g.add(label)
        n_alt = absorb(raw, odds, label, e["commence_time"], MARKETS, eid=eid)
        if not n_alt and alt_supported:
            try:
                absorb(raw, client.get_odds(SPORT, event_id=eid, markets=list(ALT_MARKETS)), label, e["commence_time"], ALT_MARKETS, eid=eid, alt=True)
            except Exception as err:
                print(f"alternate lines not available ({err})")
                alt_supported = False
        alt_seen += n_alt

    if events and not succeeded_g:
        print(f"ERROR: all {len(events)} NFL odds calls failed; preserving existing props.json")
        raise SystemExit(1)

    props = []
    dropped_bad = 0
    for (nn, mk, _eid), r in raw.items():
        books = []
        for key, b in r["books"].items():
            # a book can list alternate lines; keep its main one (closest to a coin flip), preferring clean two-sided quotes
            best = None
            mains = {pt: v for pt, v in b["lines"].items() if pt not in b["alt"]} or b["lines"]
            for pt, s in mains.items():
                o, u = s.get("over"), s.get("under")
                clean2 = valid_two_sided(o, u)
                o_ok = o if valid_price(o) else None
                u_ok = u if valid_price(u) else None
                if o_ok is None and u_ok is None:
                    continue
                if o_ok is not None and u_ok is not None and not clean2:
                    # placeholder/broken two-sided quote (e.g. -25000/-25000 or dead exchange orderbook)
                    dropped_bad += 1
                    continue
                score = (0 if clean2 else 1, abs(implied(o_ok) - implied(u_ok)) if clean2 else 1.0)
                if best is None or score < best[0]:
                    best = (score, pt, o_ok, u_ok)
            if best is None:
                continue
            _, pt, o, u = best
            books.append({"book": key, "title": b["title"], "line": pt, "over": o, "under": u})
        if not books:
            continue

        two_books = dedup_by_family([x for x in books if valid_two_sided(x["over"], x["under"])])
        line_pool = two_books or dedup_by_family(books)
        lines = sorted(x["line"] for x in line_pool)
        cons = stats.median_low(lines)

        # sharp-weighted power-devig fair chance of the over across deduplicated clean two-sided feeds at consensus
        clean_at = [x for x in two_books if x["line"] == cons]
        if clean_at:
            holds = [market_hold(x["over"], x["under"]) for x in clean_at]
            ws = [book_weight(x["title"], h) for x, h in zip(clean_at, holds)]
            ps = [power_devig(x["over"], x["under"]) for x in clean_at]
            fair = round(sum(w * p for w, p in zip(ws, ps)) / sum(ws), 4)
            med_hold = round(stats.median(holds), 4)
        else:
            fair, med_hold = None, None

        overs = [x for x in books if valid_price(x["over"])]
        unders = [x for x in books if valid_price(x["under"])]
        bo = min(overs, key=lambda x: (x["line"], -profit(x["over"]))) if overs else None
        bu = min(unders, key=lambda x: (-x["line"], -profit(x["under"]))) if unders else None

        def pick(x, side, p):
            if not x:
                return None
            ev = None
            if p is not None and x["line"] == cons:
                ev = round((p * profit(x[side]) - (1 - p)) * 100, 1)
            return {"book": x["book"], "title": x["title"], "line": x["line"], "price": x[side], "ev": ev}

        # best price vs leave-one-out clean no-vig market (excluding same odds-provider family)
        value = None
        if len(clean_at) >= 3:
            for x in books:
                if x["line"] != cons:
                    continue
                xfam = book_family(x["title"])
                others = [y for y in clean_at if book_family(y["title"]) != xfam]
                if len(others) < 2:
                    continue
                ow = sum(book_weight(y["title"], market_hold(y["over"], y["under"])) for y in others)
                ofair = sum(book_weight(y["title"], market_hold(y["over"], y["under"])) * power_devig(y["over"], y["under"]) for y in others) / ow
                for side, prob in (("over", ofair), ("under", 1 - ofair)):
                    if not valid_price(x[side]):
                        continue
                    ev = round((prob * profit(x[side]) - (1 - prob)) * 100, 1)
                    if value is None or ev > value["ev"]:
                        value = {"side": side, "book": x["book"], "title": x["title"],
                                 "line": cons, "price": x[side], "ev": ev}

        cands = lookup.get(nn, [])
        match = next((p for p in cands if p["team"] == r["team"]), cands[0] if cands else None)
        all_lines = sorted(x["line"] for x in books)

        props.append({
            "pid": match["id"] if match else None,
            "name": match["name"] if match else r["name"],
            "pos": match["pos"] if match else None,
            "team": match["team"] if match else r["team"],
            "game": r["game"], "kick": r["kick"], "market": mk,
            "line": cons, "fair": fair, "n": len(clean_at), "hold": med_hold,
            "gap": round(all_lines[-1] - all_lines[0], 1),
            "bestOver": pick(bo, "over", fair),
            "bestUnder": pick(bu, "under", None if fair is None else 1 - fair),
            "value": value,
            "books": sorted(books, key=lambda x: x["title"]),
        })
    if dropped_bad:
        print(f"dropped {dropped_bad} placeholder/extreme-hold book quotes")

    if failed_g:
        try:
            prev = json.load(open("props.json", encoding="utf-8"))
            kept = [p for p in prev.get("props", []) if p.get("game") in failed_g and when(p["kick"]) > now]
            if kept:
                props.extend(kept)
                print(f"preserved {len(kept)} prior props for {len(failed_g)} failed game(s)")
        except Exception:
            pass

    tmp_p = "props.json.tmp"
    with open(tmp_p, "w", encoding="utf-8") as f:
        json.dump({"updated": now.isoformat(), "games": games, "props": props}, f, separators=(",", ":"))
    os.replace(tmp_p, "props.json")
    # alt ladders: every clean line each big US book offers, for the app's alt-line ladder
    titles, ladders, multi = sorted(ALT_BOOKS), {}, 0
    ti = {t: i for i, t in enumerate(titles)}
    keymap = {(norm(p["name"]), p["market"], p.get("game")): (p["pid"] or p["name"]) + "|" + p["market"] for p in props}
    for (nn, mk, _eid), r in raw.items():
        if mk == "atd" or (nn, mk, r["game"]) not in keymap: continue
        rows = []
        for b in r["books"].values():
            if b["title"] not in ti: continue
            for pt, sides in sorted(b["lines"].items()):
                o, u = sides.get("over"), sides.get("under")
                if o is not None and u is not None and not valid_two_sided(o, u):
                    continue
                if valid_price(o) or valid_price(u):
                    rows.append([ti[b["title"]], pt, o if valid_price(o) else None, u if valid_price(u) else None])
            if len(b["lines"]) > 1: multi += 1
        if rows: ladders[keymap[(nn, mk, r["game"])]] = rows
    tmp_a = "alts.json.tmp"
    with open(tmp_a, "w", encoding="utf-8") as f:
        json.dump({"updated": now.isoformat(), "books": titles, "props": ladders}, f, separators=(",", ":"))
    os.replace(tmp_a, "alts.json")
    print(f"wrote alts.json: {len(ladders)} props; {multi} book ladders with more than one line; "
          f"{alt_seen} alternate prices tagged in the regular call; separate alternates supported: {alt_supported}")

    q = client.last_quota
    print(f"wrote props.json: {len(props)} props from {len(games)} games"
          + (f" ({q.used}/{q.limit} requests used today)" if q else ""))


if __name__ == "__main__":
    main()
