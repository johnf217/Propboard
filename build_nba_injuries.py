"""
build_nba_injuries.py  v1 (Prop Board NBA, 2026-10-27)
Writes nba/injuries.json: each listed player's status (Out, Doubtful, Questionable, Probable, Day-To-Day) and note,
keyed by ESPN athlete id (the same ids as nba/players.json). Source: ESPN's public NBA injuries feed (free, no key),
the same feed the NFL injuries use. Teams set statuses by 5 p.m. local the day before a game and update them on game day.
"""
import json, os, re, urllib.request
from datetime import datetime, timezone

ESPN = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries"


def status_code(s):
    s = (s or "").lower()
    if s.startswith("out") or "suspen" in s or "injured reserve" in s: return "Out"
    if s.startswith("doubt"): return "Doubtful"
    if s.startswith("quest"): return "Questionable"
    if s.startswith("prob"): return "Probable"
    if "day-to-day" in s or "day to day" in s: return "Day-To-Day"
    return None


def rows_from(data):
    rows = []
    def walk(node):
        if isinstance(node, dict):
            ath = node.get("athlete")
            if isinstance(ath, dict) and node.get("status"):
                es = str(ath.get("id") or "")
                if not es:   # the league-wide feed often leaves out the id; it's inside the player link instead
                    for lk in ath.get("links") or []:
                        m = re.search(r"/id/(\d+)", str(lk.get("href", "")))
                        if m: es = m.group(1); break
                st = node.get("status")
                st = st.get("name") or st.get("type") if isinstance(st, dict) else st
                rows.append({"id": es, "name": ath.get("displayName"), "status": st,
                             "note": node.get("shortComment") or node.get("longComment") or "", "date": node.get("date")})
            for v in node.values(): walk(v)
        elif isinstance(node, list):
            for v in node: walk(v)
    walk(data)
    return rows


def main():
    try:
        with urllib.request.urlopen(urllib.request.Request(ESPN, headers={"User-Agent": "Mozilla/5.0"}), timeout=30) as r:
            rows = rows_from(json.load(r))
    except Exception as e:
        print("ESPN NBA injuries failed:", e); return            # keep yesterday's file rather than writing an empty one
    out = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "players": {}}
    for r in rows:
        st = status_code(r["status"])
        if st and r["id"]:
            out["players"][r["id"]] = {"st": st, "note": re.sub(r"\s+", " ", r["note"])[:140], "d": (r["date"] or "")[:10]}
    if not out["players"]:
        print("ESPN NBA injuries returned nobody; keeping the old file"); return
    os.makedirs("nba", exist_ok=True)
    json.dump(out, open("nba/injuries.json", "w"), separators=(",", ":"))
    print(f"wrote nba/injuries.json: {len(out['players'])} players listed")


if __name__ == "__main__":
    main()
