"""
Build player_logs.json for Prop Board from nflverse weekly player stats.

Usage:
    pip install pandas nflreadpy        # nflreadpy optional but preferred
    python build_logs.py                # current + previous season
    python build_logs.py 2025 2026      # specific seasons

Put the resulting player_logs.json in the same folder as index.html.
"""
import json, sys, datetime
import pandas as pd

POSITIONS = {"QB", "RB", "WR", "TE"}


def load(seasons):
    try:
        import nflreadpy as nfl
        return nfl.load_player_stats(seasons=seasons, summary_level="week").to_pandas()
    except Exception as e:
        print(f"nflreadpy unavailable ({e}); falling back to CSV downloads")
    frames = []
    base = "https://github.com/nflverse/nflverse-data/releases/download"
    for y in seasons:
        for url in (f"{base}/stats_player/stats_player_week_{y}.csv",
                    f"{base}/player_stats/player_stats_{y}.csv"):
            try:
                frames.append(pd.read_csv(url, low_memory=False))
                print(f"loaded {url}")
                break
            except Exception:
                continue
        else:
            print(f"no data found for {y}")
    return pd.concat(frames, ignore_index=True)


def load_player_meta():
    """gsis_id -> {'hs': NFL.com headshot URL, 'es': ESPN player id} from the nflverse players table."""
    try:
        try:
            import nflreadpy as nfl
            pl = nfl.load_players().to_pandas()
        except Exception:
            pl = pd.read_csv("https://github.com/nflverse/nflverse-data/releases/download/players/players.csv", low_memory=False)
        idc = next(c for c in ("gsis_id", "player_id") if c in pl.columns)
        hc = next((c for c in ("headshot", "headshot_url") if c in pl.columns), None)
        ec = "espn_id" if "espn_id" in pl.columns else None
        pl = pl.dropna(subset=[idc])
        hs = pl[hc] if hc else [None] * len(pl)
        es = pl[ec] if ec else [None] * len(pl)
        meta = {}
        for pid, h, e in zip(pl[idc], hs, es):
            m = {}
            if isinstance(h, str) and h.startswith("http"):
                m["hs"] = h
            if e is not None and pd.notna(e):
                try:
                    m["es"] = str(int(float(e)))
                except (ValueError, TypeError):
                    pass
            if m:
                meta[pid] = m
        print(f"player meta: {len(meta)} players ({sum('hs' in v for v in meta.values())} NFL.com photos, {sum('es' in v for v in meta.values())} ESPN ids)")
        return meta
    except Exception as e:
        print(f"no players table for photos ({e})")
        return {}


def col(df, *names):
    for n in names:
        if n in df.columns:
            return df[n]
    return pd.Series(0, index=df.index)


def main():
    this_year = datetime.date.today().year if datetime.date.today().month >= 9 else datetime.date.today().year - 1
    seasons = [int(a) for a in sys.argv[1:]] or [this_year - 1, this_year]
    df = load(seasons)

    df = df[col(df, "season_type").fillna("REG").isin(["REG", "POST"])]
    df = df[col(df, "position").isin(POSITIONS)]

    out = pd.DataFrame({
        "id":   col(df, "player_id"),
        "name": col(df, "player_display_name", "player_name"),
        "pos":  col(df, "position"),
        "team": col(df, "team", "recent_team"),
        "s":    col(df, "season"),
        "w":    col(df, "week"),
        "o":    col(df, "opponent_team"),
        "pa":   col(df, "attempts"),
        "py":   col(df, "passing_yards"),
        "ptd":  col(df, "passing_tds"),
        "ca":   col(df, "carries"),
        "ry":   col(df, "rushing_yards"),
        "rtd":  col(df, "rushing_tds"),
        "tgt":  col(df, "targets"),
        "rec":  col(df, "receptions"),
        "rey":  col(df, "receiving_yards"),
        "retd": col(df, "receiving_tds"),
    })
    hs_col = next((c for c in ("headshot_url", "headshot") if c in df.columns), None)
    out["hs"] = df[hs_col] if hs_col else None
    meta = load_player_meta()

    num = ["s", "w", "pa", "py", "ptd", "ca", "ry", "rtd", "tgt", "rec", "rey", "retd"]
    out[num] = out[num].fillna(0).round().astype(int)
    out = out.sort_values(["id", "s", "w"])

    players = []
    for pid, g in out.groupby("id"):
        last = g.iloc[-1]
        logs = g[["s", "w", "o"] + num[2:]].to_dict("records")
        if len(logs) < 3:          # skip players with barely any games
            continue
        m = meta.get(pid, {})
        hs = g["hs"].dropna()
        hs = hs.iloc[-1] if len(hs) else m.get("hs")
        player = {"id": pid, "name": last["name"], "pos": last["pos"], "team": last["team"], "logs": logs}
        if isinstance(hs, str) and hs.startswith("http"):
            player["hs"] = hs
        if m.get("es"):
            player["es"] = m["es"]
        players.append(player)

    players.sort(key=lambda p: p["name"])
    latest = out[out["s"] == out["s"].max()]
    payload = {
        "season": int(out["s"].max()),
        "updated": f"{int(out['s'].max())} week {int(latest['w'].max())}",
        "players": players,
    }
    with open("player_logs.json", "w") as f:
        json.dump(payload, f, separators=(",", ":"))
    print(f"wrote player_logs.json — {len(players)} players")
    try:
        write_extras(seasons, df, {p["id"] for p in players})
    except Exception as e:                       # extras only sharpen the sims; never block the logs
        print(f"player_extras.json not updated ({e})")


def _frame(loader, url):
    try:
        import nflreadpy as nfl
        return getattr(nfl, loader[0])(**loader[1]).to_pandas()
    except Exception:
        return pd.read_csv(url, low_memory=False)


def write_extras(seasons, stats, keep):
    """player_extras.json for the sims (the app never loads it): per game, offensive snap share, receiving air yards,
    and targets / carries inside the opponent's 10. Rows: [season, week, snap share, air yards, inside-10 targets, inside-10 carries]"""
    base = "https://github.com/nflverse/nflverse-data/releases/download"
    ex = {}
    def put(pid, s, w, i, v):
        if pid in keep: ex.setdefault(pid, {}).setdefault((int(s), int(w)), [None, None, 0, 0])[i] = v
    # air yards from the weekly stats already loaded
    if "receiving_air_yards" in stats.columns:
        for pid, s, w, ay in zip(stats["player_id"], stats["season"], stats["week"], stats["receiving_air_yards"]):
            if pd.notna(ay): put(pid, s, w, 1, int(round(ay)))
    # snap share (snap counts use PFR ids; the players table maps them to gsis ids)
    pl = _frame(("load_players", {}), f"{base}/players/players.csv")
    pfr = dict(zip(pl["pfr_id"], pl["gsis_id"])) if "pfr_id" in pl.columns else {}
    for y in seasons:
        try:
            sc = _frame(("load_snap_counts", {"seasons": [y]}), f"{base}/snap_counts/snap_counts_{y}.csv")
        except Exception as e:
            print(f"no snap counts for {y} ({e})"); continue
        sc = sc[(sc["game_type"] == "REG") & (sc["offense_snaps"] > 0)]
        for pf, s, w, pct in zip(sc["pfr_player_id"], sc["season"], sc["week"], sc["offense_pct"]):
            g = pfr.get(pf)
            if g: put(g, s, w, 0, round(float(pct), 2))
    # inside-10 targets and carries from play-by-play
    cols = ["season_type", "week", "yardline_100", "receiver_player_id", "rusher_player_id", "two_point_attempt", "pass_attempt", "rush_attempt"]
    for y in seasons:
        try:
            pbp = _frame(("load_pbp", {"seasons": [y]}), f"{base}/pbp/play_by_play_{y}.csv.gz")
        except Exception as e:
            print(f"no play-by-play for {y} ({e})"); continue
        pbp = pbp[[c for c in cols if c in pbp.columns]]
        pbp = pbp[(pbp["season_type"] == "REG") & (pbp["yardline_100"] <= 10) & (pbp["two_point_attempt"] != 1)]
        for col, flag, i in (("receiver_player_id", "pass_attempt", 2), ("rusher_player_id", "rush_attempt", 3)):
            q = pbp[(pbp[flag] == 1) & pbp[col].notna()].groupby([col, "week"]).size()
            for (pid, w), n in q.items():
                put(pid, y, w, i, int(n))
    out = {pid: [[s, w] + v for (s, w), v in sorted(d.items())] for pid, d in ex.items()}
    with open("player_extras.json", "w") as f:
        json.dump({"seasons": seasons, "players": out}, f, separators=(",", ":"))
    print(f"wrote player_extras.json — {len(out)} players")


if __name__ == "__main__":
    main()
