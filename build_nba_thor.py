"""
build_nba_thor.py  v1 (Prop Board NBA, 2026-12-26)
Pulls free Thor API Sandbox NBA context into nba/thor.json:
  - Pre-tip minutes forecast & minutes_risk (/v1/nba/minutes)
  - Official NBA injury report + unsubmitted-team flags (/v1/nba/injuries)
  - Likely primary defenders & matchup indices (/v1/nba/games/{id}/matchups, once/day)
  - Quarter-by-quarter rotation & Q4 closing patterns (/v1/nba/players/{id}/rotation, once/day)
  - League blowout minutes-drop study (/v1/nba/blowouts, once/day)

Fits well within Thor's free Sandbox quota (~150 req/day out of 1,000/day).
Needs THOR_API_KEY in GitHub Actions secrets. Skips cleanly if unset.
"""
import datetime as dt
import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/New_York")
except Exception:
    ET = None

API_BASE = "https://thor-api.com/v1/nba"
MAX_REQUESTS_PER_RUN = 180
MAX_ROTATIONS_PER_RUN = 120

# Normalize standard NBA abbreviations to ESPN abbreviations used in nba/players.json
NBA_TO_ESPN = {
    "GSW": "GS", "NOP": "NO", "NYK": "NY", "SAS": "SA", "UTA": "UTAH", "WAS": "WSH",
    "BRK": "BKN", "PHO": "PHX", "CHO": "CHA",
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


def norm_team(abbr):
    s = (abbr or "").strip().upper()
    return NBA_TO_ESPN.get(s, s)


def norm_name(n):
    n = unicodedata.normalize("NFKD", n or "").encode("ascii", "ignore").decode("ascii")
    n = n.lower().replace("-", " ")
    n = re.sub(r"\b([a-z])\.\s*([a-z])\.\b", r"\1\2", n)
    n = re.sub(r"[.'’]", "", n)
    n = re.sub(r"\b([a-z])\s+([a-z])\b", r"\1\2", n)
    n = re.sub(r"\b(jr|sr|ii|iii|iv|v)\b", "", n)
    n = re.sub(r"\s+", " ", n).strip()
    return ALIASES.get(n, n)


def num(v, digits=None):
    if v is None or isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if x != x or x in (float("inf"), float("-inf")):
        return None
    return round(x, digits) if digits is not None else x


def when(s):
    d = dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)


def to_et(ts_dt):
    if ET is not None:
        return ts_dt.astimezone(ET)
    # US Eastern DST fallback for Windows environments without tzdata
    u = ts_dt.astimezone(dt.timezone.utc)
    y = u.year
    mar1 = dt.datetime(y, 3, 1, tzinfo=dt.timezone.utc)
    dst_start = mar1 + dt.timedelta(days=(6 - mar1.weekday()) % 7 + 7, hours=7)
    nov1 = dt.datetime(y, 11, 1, tzinfo=dt.timezone.utc)
    dst_end = nov1 + dt.timedelta(days=(6 - nov1.weekday()) % 7, hours=6)
    off = -4 if dst_start <= u < dst_end else -5
    return u.astimezone(dt.timezone(dt.timedelta(hours=off)))


def et_date(ts_dt):
    return to_et(ts_dt).strftime("%Y-%m-%d")


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except Exception as e:
        print(f"warning: could not read {path}: {e}")
        return default


def atomic_dump(obj, path):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, separators=(",", ":"))
    os.replace(tmp, path)


def build_resolver(players):
    """Strictly team-scoped NBA player resolver (matches build_nba_props.py)."""
    by_exact = {}
    by_team = {}
    for p in players:
        pid, nm, tm = p["id"], p["n"], p["t"]
        nn = norm_name(nm)
        by_exact.setdefault(nn, []).append((pid, tm, nm))
        by_team.setdefault(tm, []).append((pid, nn, nm))

    def resolve(raw_name, team=None):
        nn = norm_name(raw_name)
        if not nn:
            return None
        cands = by_exact.get(nn, [])
        if team:
            tc = [x for x in cands if x[1] == team]
            if len(tc) == 1:
                return tc[0][0]
            if len(tc) > 1:
                return None
        elif len(cands) == 1:
            return cands[0][0]

        # Team-scoped prefix/initial/spelling match only when team is known
        parts = nn.split()
        if team and len(parts) >= 2:
            first, last = parts[0], " ".join(parts[1:])
            hits = []
            for pid, pnn, _ in by_team.get(team, []):
                pp = pnn.split()
                if len(pp) < 2:
                    continue
                if " ".join(pp[1:]) == last or pp[-1] == parts[-1]:
                    if (len(first) == 1 and pp[0][0] == first) or pp[0].startswith(first) or first.startswith(pp[0]):
                        hits.append(pid)
                    elif len(first) >= 4 and len(pp[0]) >= 4 and first[:4] == pp[0][:4]:
                        hits.append(pid)
            if len(hits) == 1:
                return hits[0]
        # Unique league-wide exact fallback only if roster trade lagged ESPN
        if len(cands) == 1:
            return cands[0][0]
        return None

    return resolve


class ThorClient:
    def __init__(self, api_key, max_requests=MAX_REQUESTS_PER_RUN):
        self.api_key = api_key
        self.max_requests = max_requests
        self.used = 0
        self.rate_limited = False

    def get(self, path, params=None):
        if self.rate_limited or self.used >= self.max_requests:
            return None
        url = API_BASE + path
        if params:
            q = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
            if q:
                url += "?" + q
        req = urllib.request.Request(
            url,
            headers={
                "X-API-Key": self.api_key,
                "Accept": "application/json",
                "User-Agent": "PropBoard-NBA/1.0",
            },
        )
        for attempt in range(2):
            self.used += 1
            try:
                with urllib.request.urlopen(req, timeout=25) as r:
                    return json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    if attempt == 0:
                        time.sleep(2.5)
                        continue
                    print(f"Thor 429 rate/quota limit on {path}; preserving existing data")
                    self.rate_limited = True
                    return None
                if e.code == 404:
                    return None
                print(f"Thor HTTP {e.code} on {path}")
                return None
            except Exception as e:
                print(f"Thor request failed on {path}: {e}")
                return None
        return None


def parse_range(v):
    if isinstance(v, (list, tuple)) and len(v) >= 2:
        lo, hi = num(v[0], 1), num(v[1], 1)
        return [lo, hi] if lo is not None and hi is not None else None
    if isinstance(v, dict):
        lo = num(v.get("low") if v.get("low") is not None else v.get("min") if v.get("min") is not None else v.get("p10"), 1)
        hi = num(v.get("high") if v.get("high") is not None else v.get("max") if v.get("max") is not None else v.get("p90"), 1)
        return [lo, hi] if lo is not None and hi is not None else None
    return None


def parse_teammates_out(v):
    if not isinstance(v, list):
        return []
    out = []
    for item in v:
        if isinstance(item, str) and item.strip():
            out.append(item.strip())
        elif isinstance(item, dict):
            nm = item.get("name") or item.get("player_name")
            if nm:
                out.append(str(nm).strip())
    return out[:4]


def short_def_name(name):
    parts = (name or "").strip().split()
    return f"{parts[0][0]}. {' '.join(parts[1:])}" if len(parts) > 1 else (name or "")


def parse_rotation_rows(rows):
    if not isinstance(rows, list) or not rows:
        return None
    # Pick latest season, preferring the latest game_type with data
    valid = [r for r in rows if isinstance(r, dict) and r.get("period") in (1, 2, 3, 4)]
    if not valid:
        return None
    latest_season = max(str(r.get("season") or "") for r in valid)
    cur = [r for r in valid if str(r.get("season") or "") == latest_season]
    playoff = [r for r in cur if r.get("game_type") == "playoff" and (r.get("games_sample") or 0) >= 3]
    regular = [r for r in cur if r.get("game_type") != "playoff"]
    use = playoff if playoff else (regular or cur)
    by_p = {}
    sample = 0
    for r in use:
        p = int(r["period"])
        by_p[p] = [
            num(r.get("avg_minutes"), 1) or 0.0,
            int(round(num(r.get("avg_exit_sec"), 0) or 0)),
            num(r.get("pct_starter"), 2) or 0.0,
        ]
        sample = max(sample, int(r.get("games_sample") or 0))
    if not by_p:
        return None
    q = [by_p.get(p, [0.0, 0, 0.0]) for p in (1, 2, 3, 4)]
    return {"g": sample, "q": q}


def slate_dates_to_fetch(now_utc):
    today_et = et_date(now_utc)
    dates = [today_et]
    props = load_json("nba/props.json", {})
    for p in props.get("props", []):
        tip = p.get("tip")
        if not tip:
            continue
        try:
            t = when(tip)
            if t > now_utc:
                d = et_date(t)
                if d not in dates:
                    dates.append(d)
        except Exception:
            continue
    return sorted(dates)[:2]  # at most today + tomorrow ET


def active_prop_pids():
    props = load_json("nba/props.json", {})
    return {str(p["pid"]) for p in props.get("props", []) if p.get("pid")}


def main():
    api_key = (os.environ.get("THOR_API_KEY") or "").strip()
    if not api_key:
        print("THOR_API_KEY not set; skipping Thor NBA update")
        return

    now = dt.datetime.now(dt.timezone.utc)
    today_et = et_date(now)
    min_age = float(os.environ.get("MIN_AGE_HOURS") or 0)
    prev = load_json("nba/thor.json", {})
    if not isinstance(prev, dict):
        prev = {}

    if min_age and prev.get("updated"):
        try:
            if (now - when(prev["updated"])).total_seconds() < min_age * 3600:
                print("nba/thor.json is fresh; backup run not needed")
                return
        except Exception:
            pass

    players_list = load_json("nba/players.json", {}).get("players", [])
    resolve = build_resolver(players_list)
    client = ThorClient(api_key)

    # 1. Team id -> ESPN team abbreviation map (cached daily inside nba/thor.json)
    teams_cache = prev.get("teams_map") if prev.get("teams_date") == today_et and isinstance(prev.get("teams_map"), dict) else None
    if not teams_cache:
        res = client.get("/teams")
        if isinstance(res, dict) and isinstance(res.get("data"), list):
            teams_cache = {t["id"]: norm_team(t.get("abbreviation")) for t in res["data"] if t.get("id") and t.get("abbreviation")}
        else:
            teams_cache = prev.get("teams_map") if isinstance(prev.get("teams_map"), dict) else {}

    target_dates = slate_dates_to_fetch(now)
    prev_slates = prev.get("slates") if isinstance(prev.get("slates"), dict) else {}
    slates = {}
    # Keep yesterday's slate if present (for late West Coast games crossing midnight ET)
    yest_et = (to_et(now) - dt.timedelta(days=1)).strftime("%Y-%m-%d")
    if yest_et in prev_slates:
        slates[yest_et] = prev_slates[yest_et]

    espn_to_thor = {}
    any_success = False

    for d_str in target_dates:
        old_slate = prev_slates.get(d_str) if isinstance(prev_slates.get(d_str), dict) else {}
        slate = {
            "report_at": old_slate.get("report_at"),
            "unsubmitted": list(old_slate.get("unsubmitted") or []),
            "injuries": dict(old_slate.get("injuries") or {}),
            "matchup_date": old_slate.get("matchup_date"),
            "players": dict(old_slate.get("players") or {}),
        }

        # 2. Official NBA injury report + unsubmitted-team detection
        inj_res = client.get("/injuries", {"date": d_str})
        if isinstance(inj_res, dict) and isinstance(inj_res.get("data"), list):
            any_success = True
            unsub = set()
            inj_map = {}
            report_at = None
            for row in inj_res["data"]:
                if not isinstance(row, dict):
                    continue
                if row.get("report_at") and (not report_at or str(row["report_at"]) > str(report_at)):
                    report_at = row["report_at"]
                tm = teams_cache.get(row.get("team_id")) or norm_team(row.get("team") or row.get("team_abbr"))
                if row.get("submitted") is False:
                    if tm:
                        unsub.add(tm)
                    continue
                st = row.get("status")
                nm = row.get("player_name") or row.get("name")
                if st and nm:
                    pid = resolve(nm, tm)
                    if pid:
                        inj_map[pid] = {
                            "st": st,
                            "rsn": (row.get("reason") or "")[:90],
                        }
            slate["report_at"] = report_at
            slate["unsubmitted"] = sorted(unsub)
            slate["injuries"] = inj_map
            print(f"Thor injuries {d_str}: {len(inj_map)} matched, {len(unsub)} unsubmitted teams")

        # 3. Pre-tip minutes forecasts & risk flags (1 call covers whole slate)
        min_res = client.get("/minutes", {"date": d_str})
        if isinstance(min_res, dict) and isinstance(min_res.get("data"), list):
            any_success = True
            rows = min_res["data"]
            matched = unmatched = 0
            if rows and isinstance(rows[0], dict):
                print(f"Thor minutes {d_str}: {len(rows)} rows (keys: {', '.join(sorted(rows[0].keys())[:14])})")
            fresh_players = {}
            for row in rows:
                if not isinstance(row, dict):
                    continue
                tm = teams_cache.get(row.get("team_id")) or norm_team(row.get("team") or row.get("team_abbr"))
                nm = row.get("name") or row.get("player_name")
                pid = resolve(nm, tm)
                if not pid:
                    unmatched += 1
                    continue
                matched += 1
                tid = row.get("player_id")
                if tid:
                    espn_to_thor[pid] = tid
                prev_p = slate["players"].get(pid, {})
                entry = {
                    "tid": tid or prev_p.get("tid"),
                    "exp": num(row.get("expected_minutes"), 1),
                    "rng": parse_range(row.get("range")),
                    "usual": num(row.get("usual_minutes"), 1),
                    "l3": num(row.get("last3_minutes"), 1),
                    "rec": num(row.get("recent_minutes"), 1),
                    "risk": (str(row.get("minutes_risk")).lower() if row.get("minutes_risk") else None),
                    "tm_out": parse_teammates_out(row.get("teammates_out")),
                    "tm_eff": num(row.get("teammates_out_effect"), 1),
                    "bo_prob": num(row.get("blowout_prob"), 3),
                    "bo_eff": num(row.get("blowout_effect"), 1),
                    "b2b_eff": num(row.get("back_to_back_effect"), 1),
                    "foul": num(row.get("foul_out_rate"), 3),
                    "min_dec": num(row.get("minutes_decided_rate"), 3),
                    "inj": row.get("injury") if isinstance(row.get("injury"), str) else (row.get("injury", {}).get("status") if isinstance(row.get("injury"), dict) else None),
                }
                # Carry over cached matchup fields if already fetched today
                for mk in ("outlook", "mu", "defs"):
                    if mk in prev_p:
                        entry[mk] = prev_p[mk]
                fresh_players[pid] = {k: v for k, v in entry.items() if v is not None and v != []}
            if fresh_players:
                # Preserve any players with matchup info not yet in minutes
                for pid, old_p in slate["players"].items():
                    if pid not in fresh_players and ("mu" in old_p or "defs" in old_p):
                        fresh_players[pid] = old_p
                slate["players"] = fresh_players
            print(f"Thor minutes {d_str}: matched {matched}, unmatched {unmatched}")

        # 4. Defender matchups (refreshed once per ET day per slate)
        if slate.get("matchup_date") != today_et and not client.rate_limited:
            g_res = client.get("/games", {"date": d_str})
            games_list = g_res.get("data", []) if isinstance(g_res, dict) and isinstance(g_res.get("data"), list) else []
            mu_ok = 0
            mu_players = 0
            for g in games_list:
                gid = g.get("id")
                if not gid or g.get("status") == "final":
                    continue
                m_res = client.get(f"/games/{gid}/matchups")
                m_data = m_res.get("data") if isinstance(m_res, dict) else None
                if not isinstance(m_data, dict):
                    continue
                mu_ok += 1
                any_success = True
                for mp in m_data.get("players") or []:
                    if not isinstance(mp, dict):
                        continue
                    tm = teams_cache.get(mp.get("team_id"))
                    pid = resolve(mp.get("name"), tm)
                    if not pid:
                        continue
                    tid = mp.get("player_id")
                    if tid:
                        espn_to_thor.setdefault(pid, tid)
                    entry = slate["players"].setdefault(pid, {})
                    if tid and not entry.get("tid"):
                        entry["tid"] = tid
                    if mp.get("outlook"):
                        entry["outlook"] = mp["outlook"]
                    mi = mp.get("matchup_index")
                    if isinstance(mi, dict):
                        clean_mi = {k: num(mi.get(k), 2) for k in ("pts", "fga", "fg3a", "ast", "tov") if num(mi.get(k), 2) is not None}
                        if clean_mi:
                            entry["mu"] = clean_mi
                    defs = []
                    for df in (mp.get("likely_defenders") or [])[:3]:
                        if not isinstance(df, dict) or not df.get("name"):
                            continue
                        prof = df.get("profile") if isinstance(df.get("profile"), dict) else {}
                        h2h = df.get("head_to_head") if isinstance(df.get("head_to_head"), dict) else {}
                        d_obj = {
                            "n": short_def_name(df["name"]),
                            "sh": num(df.get("share"), 2),
                            "idx": num(prof.get("pts_index"), 2),
                            "rk": prof.get("pts_index_rank"),
                            "of": prof.get("ranked_in_group"),
                        }
                        if h2h.get("games"):
                            d_obj["h2h"] = {
                                "g": int(h2h["games"]),
                                "pts": h2h.get("pts"),
                                "exp": num(h2h.get("expected_pts"), 1),
                                "idx": num(h2h.get("pts_index"), 2),
                            }
                        defs.append({k: v for k, v in d_obj.items() if v is not None})
                    if defs:
                        entry["defs"] = defs
                    mu_players += 1
            if mu_ok or not games_list:
                slate["matchup_date"] = today_et
            print(f"Thor matchups {d_str}: {mu_ok} games, {mu_players} players matched")

        slates[d_str] = slate

    # 5. League blowout minutes-drop study (once per day)
    blowouts = prev.get("blowouts") if isinstance(prev.get("blowouts"), dict) else {}
    if blowouts.get("d") != today_et and not client.rate_limited:
        b_res = client.get("/blowouts", {"market": "points"})
        if isinstance(b_res, dict):
            any_success = True
            root = b_res.get("data") if isinstance(b_res.get("data"), dict) else b_res
            b_players = {}
            for bp in (root.get("players") or []):
                if not isinstance(bp, dict):
                    continue
                tm = teams_cache.get(bp.get("team_id")) or norm_team(bp.get("team") or bp.get("team_abbr"))
                pid = resolve(bp.get("name") or bp.get("player_name"), tm)
                if not pid:
                    continue
                drop = num(bp.get("minutes_change") if bp.get("minutes_change") is not None else bp.get("blowout_effect") if bp.get("blowout_effect") is not None else bp.get("minutes_drop"), 1)
                if drop is not None:
                    b_players[pid] = {
                        "drop": drop,
                        "g": bp.get("games") or bp.get("blowout_games"),
                    }
            blowouts = {"d": today_et, "players": b_players}
            print(f"Thor blowouts: {len(b_players)} active players flagged")

    # 6. Quarter rotation & Q4 closing patterns for active prop players (cached once per ET day per player)
    rotations = dict(prev.get("rotations") or {}) if isinstance(prev.get("rotations"), dict) else {}
    # Prune stale rotations older than 7 days
    cutoff_7d = (to_et(now) - dt.timedelta(days=7)).strftime("%Y-%m-%d")
    rotations = {pid: r for pid, r in rotations.items() if isinstance(r, dict) and str(r.get("d") or "") >= cutoff_7d}

    prop_pids = active_prop_pids()
    # Collect thor ids from all active slates, prioritizing players currently on the prop board
    for sl in slates.values():
        for pid, pinfo in (sl.get("players") or {}).items():
            if pinfo.get("tid"):
                espn_to_thor.setdefault(pid, pinfo["tid"])

    rot_targets = [pid for pid in espn_to_thor if (not prop_pids or pid in prop_pids)]
    rot_fetched = 0
    for pid in rot_targets:
        if rot_fetched >= MAX_ROTATIONS_PER_RUN or client.rate_limited or client.used >= client.max_requests:
            break
        existing = rotations.get(pid)
        if existing and existing.get("d") == today_et:
            continue
        tid = espn_to_thor[pid]
        r_res = client.get(f"/players/{tid}/rotation")
        if isinstance(r_res, dict) and isinstance(r_res.get("data"), list):
            parsed = parse_rotation_rows(r_res["data"])
            if parsed:
                rotations[pid] = {"d": today_et, **parsed}
                rot_fetched += 1
                any_success = True
    if rot_fetched:
        print(f"Thor rotations: fetched {rot_fetched} players ({len(rotations)} cached)")

    if not any_success and prev.get("updated"):
        print("Thor API returned no fresh data; preserving existing nba/thor.json")
        return

    out = {
        "updated": now.isoformat(timespec="seconds"),
        "teams_date": today_et,
        "teams_map": teams_cache,
        "slates": slates,
        "rotations": rotations,
        "blowouts": blowouts,
    }
    atomic_dump(out, "nba/thor.json")
    print(f"wrote nba/thor.json ({client.used} Thor requests used this run)")


if __name__ == "__main__":
    main()
