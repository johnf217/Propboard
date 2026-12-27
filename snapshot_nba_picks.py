"""
snapshot_nba_picks.py  v2 (Prop Board NBA, 2026-12-25)
Saves pre-tip NBA market-verified plays to nba/picks.json so the NBA Record tab can grade
them against ESPN box scores (nba/players.json) and measure Closing Line Value (CLV %).
Only snapshots resolved ESPN players (p.pid != null) keyed by event-specific propKey.
"""
import functools
import http.server
import json
import os
import threading
from datetime import datetime, timezone
from playwright.sync_api import sync_playwright

GRAB = """() => {
  if(typeof NBA_PROPS === 'undefined' || !NBA_PROPS.length) return [];
  const top = new Set(nbaTopPlays(NBA_PROPS, false).map(p => p.propKey));
  return NBA_PROPS.filter(p => p.ok && p.pid && p.pick && p.score != null && p.tip && isUpcoming(p.tip)).map(p => {
    const tf = typeof thorFlagsFor === 'function' ? thorFlagsFor(p, p.lean) : null;
    const row = {
      k: p.propKey,
      eid: p.eid || null,
      pid: p.pid, n: p.n, t: p.team, o: p.opp, m: p.m, sd: p.lean,
      l: p.pick.line, pr: p.pick.price, bk: p.pick.title, sc: p.score,
      pm: Math.round(p.pFair * 1000) / 1000,
      mev: p.mktEV == null ? null : Math.round(p.mktEV * 1000) / 1000,
      fn: p.compN ?? null,
      top: top.has(p.propKey) ? 1 : 0,
      tip: p.tip,
      cl: p.line,
      cf: p.fair == null ? null : Math.round((p.lean === "over" ? p.fair : 1 - p.fair) * 1000) / 1000,
      cal: 1
    };
    if(tf && (tf.tp || tf.unsub.length)){
      if(tf.tp?.risk) row.trisk = tf.tp.risk;
      if(tf.tp?.exp != null) row.texp = Math.round(tf.tp.exp * 10) / 10;
      if(tf.delta != null) row.tdelta = Math.round(tf.delta * 10) / 10;
      if(tf.boProb != null) row.tbo = Math.round(tf.boProb * 1000) / 1000;
      if(tf.muVal != null) row.tmu = Math.round(tf.muVal * 100) / 100;
      row.tunsub = tf.unsub.length ? 1 : 0;
    }
    return row;
  });
}"""


def ts(s):
    d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def main():
    try:
        n_props = len(json.load(open("nba/props.json", encoding="utf-8")).get("props", []))
    except FileNotFoundError:
        n_props = 0
    if not n_props:
        print("nba/props.json has no props; skipping NBA pick snapshot")
        return

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

    handler = functools.partial(Quiet, directory=".")
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as pw:
            b = pw.chromium.launch()
            page = b.new_page(viewport={"width": 390, "height": 844})
            page.route("**/*", lambda r: r.continue_() if r.request.url.startswith("http://127.0.0.1") else r.abort())
            page.goto(f"http://127.0.0.1:{port}/nba.html")
            page.wait_for_function("window.__NBA_READY === true", timeout=60000)
            rows = page.evaluate(GRAB)
            b.close()
    finally:
        srv.shutdown()

    try:
        book = json.load(open("nba/picks.json", encoding="utf-8"))
        if not isinstance(book, dict) or not isinstance(book.get("picks"), dict):
            raise ValueError("nba/picks.json has invalid structure")
    except FileNotFoundError:
        book = {"picks": {}}

    now = datetime.now(timezone.utc)
    added = updated = 0
    for r in rows:
        if ts(r["tip"]) <= now:
            continue
        old = book["picks"].get(r["k"])
        if old and ts(old["tip"]) <= now:
            continue  # locked at tip-off
        r["ts"] = now.isoformat(timespec="minutes")
        if old and old.get("sd") == r["sd"] and "fcl" in old:
            r["fcl"], r["fcf"] = old["fcl"], old.get("fcf")
        else:
            r["fcl"], r["fcf"] = r.get("cl"), r.get("cf")
        # The first price we saw for this pick, and the first one while it was a Top play. CLV compares these with
        # the closing odds. Start over if the pick flips sides.
        same = bool(old) and old.get("sd") == r["sd"]
        if same and old.get("fpr") is not None:
            r["fts"], r["fl"], r["fpr"] = old["fts"], old["fl"], old["fpr"]
        elif same and old.get("pr") is not None and old.get("ts"):
            r["fts"], r["fl"], r["fpr"] = old["ts"], old["l"], old["pr"]
        else:
            r["fts"], r["fl"], r["fpr"] = r["ts"], r["l"], r["pr"]
        if same and old.get("tpr") is not None:
            r["tts"], r["tl"], r["tpr"] = old["tts"], old["tl"], old["tpr"]
        elif same and old.get("top") and old.get("ts"):
            r["tts"], r["tl"], r["tpr"] = old["ts"], old["l"], old["pr"]
        elif r.get("top"):
            r["tts"], r["tl"], r["tpr"] = r["ts"], r["l"], r["pr"]
        book["picks"][r["k"]] = r
        added += old is None
        updated += old is not None

    book["updated"] = now.isoformat(timespec="seconds")
    os.makedirs("nba", exist_ok=True)
    tmp = "nba/picks.json.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(book, f, separators=(",", ":"))
    os.replace(tmp, "nba/picks.json")
    print(f"nba/picks.json: {added} new, {updated} refreshed, {len(book['picks'])} total")


if __name__ == "__main__":
    main()
