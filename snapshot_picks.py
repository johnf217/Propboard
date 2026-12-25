"""Saves the model's plays to picks.json before kickoff so the Record tab can grade them later.

Runs the real app (index.html) in a headless browser so the saved scores are exactly what the board shows.
A pick is updated on every run until its game kicks off, then it's locked."""
import functools, http.server, json, os, threading
from datetime import datetime, timezone
from playwright.sync_api import sync_playwright

GRAB = """() => {
  const top = new Set(topPlays(PROPS.props.filter(p=>p.ok)).map(p=>p.key));
  return PROPS.props.filter(p=>p.ok && p.pick && p.score!=null && p.kick).map(p=>({
    k: p.key + "|" + p.kick, pid: p.pid, n: p.name, t: p.team, o: p.opp, m: p.market, sd: p.lean,
    l: p.pick.line, pr: p.pick.price, bk: p.pick.title, sc: p.score, pm: Math.round(p.pModel*1000)/1000,
    ed: Math.round(p.edge*1000)/1000, ev: p.ev==null ? null : Math.round(p.ev*1000)/1000,
    mev: p.mktEV==null ? null : Math.round(p.mktEV*1000)/1000, fn: p.fairN ?? null,
    top: top.has(p.key) ? 1 : 0, kick: p.kick,
    cl: p.line, cf: p.fair==null ? null : Math.round((p.lean==="over" ? p.fair : 1-p.fair)*1000)/1000,
    af: p.pl.logs.length ? p.pl.logs.at(-1).s*100 + p.pl.logs.at(-1).w : 0,
    cal: 3, sp: typeof simSide==="function" && simSide(p)!=null ? Math.round(simSide(p)*1000)/1000 : null }));
}"""

def ts(s):
    d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)

def main():
    try: n_props = len(json.load(open("props.json")).get("props", []))
    except Exception: n_props = 0
    if not n_props:                                     # off weeks / failed props update: nothing to grade, don't time out
        print("props.json has no props; skipping pick snapshot"); return
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a): pass
    handler = functools.partial(Quiet, directory=".")
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 8765), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as pw:
            b = pw.chromium.launch()
            page = b.new_page(viewport={"width": 390, "height": 844})
            page.route("**/*", lambda r: r.continue_() if r.request.url.startswith("http://127.0.0.1") else r.abort())
            page.goto("http://127.0.0.1:8765/index.html")
            page.wait_for_function("window.__PB_READY === true || (typeof PROPS!=='undefined' && PROPS && PROPS.props && PROPS.props.some(p=>'score' in p))", timeout=60000)
            rows = page.evaluate(GRAB)
            b.close()
    finally:
        srv.shutdown()

    try:
        book = json.load(open("picks.json", encoding="utf-8"))
        if not isinstance(book, dict) or not isinstance(book.get("picks"), dict):
            raise ValueError("picks.json has invalid structure")
    except FileNotFoundError:
        book = {"picks": {}}
    now = datetime.now(timezone.utc)
    added = updated = 0
    for r in rows:
        if ts(r["kick"]) <= now: continue                 # game already started: don't save live lines
        old = book["picks"].get(r["k"])
        if old and ts(old["kick"]) <= now: continue       # locked
        r["ts"] = now.isoformat(timespec="minutes")
        # remember where the market was when we first made this pick (reset if the model flips sides)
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
        added += old is None; updated += old is not None
    book["updated"] = now.isoformat(timespec="seconds")
    tmp = "picks.json.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(book, f, separators=(",", ":"))
    os.replace(tmp, "picks.json")
    print(f"picks.json: {added} new, {updated} refreshed, {len(book['picks'])} total")

if __name__ == "__main__":
    main()
