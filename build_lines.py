"""Writes lines.json: a running history of each prop's consensus line/prices AND per-book
price history, so the app can show line movement and detect lagging vs leading books.
Reads props.json (no API calls). Run after every props update.

props[key] holds up to 16 consensus points: [timestamp, line, over_price, under_price].
books[key][bookTitle] holds up to 12 per-book points: [timestamp, line, over_price, under_price].
The first point is always kept (the opener). Props are dropped 2 days after kickoff."""
import json, re, statistics
from datetime import datetime, timedelta, timezone

SKIP_TITLE_RE = re.compile(r"prizepicks|underdog|sleeper|dabble|\bbetr\b|parlayplay|pick\s*6", re.I)


def ts(s):
    d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def implied(a):
    return 100 / (a + 100) if a > 0 else -a / (-a + 100)


def valid_price(a):
    return isinstance(a, (int, float)) and not isinstance(a, bool) and abs(a) >= 100 and -1500 <= a <= 2500


def clean_book(b):
    t = b.get("title") or ""
    if not t or SKIP_TITLE_RE.search(t):
        return False
    o, u = b.get("over"), b.get("under")
    if o is not None and not valid_price(o):
        return False
    if u is not None and not valid_price(u):
        return False
    if o is None and u is None:
        return False
    if o is not None and u is not None:
        hold = 1.0 - 1.0 / (implied(o) + implied(u))
        if not (-0.03 <= hold <= 0.12):
            return False
    return True


def med(xs):
    """Median American odds computed in implied-probability space (avoids -105/+105 -> 0 bug)."""
    ps = [implied(x) for x in xs if valid_price(x)]
    if not ps:
        return None
    p = max(0.01, min(0.99, statistics.median(ps)))
    return round(100 * (1 - p) / p) if p <= 0.5 else round(-100 * p / (1 - p))


def main():
    props = json.load(open("props.json"))
    try:
        hist = json.load(open("lines.json"))
    except Exception:
        hist = {"props": {}, "books": {}}
    hist.setdefault("props", {})
    hist.setdefault("books", {})
    now = datetime.now(timezone.utc)
    stamp = now.isoformat(timespec="minutes")
    changed = 0
    bk_changed = 0

    for p in props.get("props", []):
        if not p.get("kick") or p.get("line") is None:
            continue
        if ts(p["kick"]) <= now:
            continue  # don't record live lines
        key = f'{p.get("pid") or p.get("name")}|{p["market"]}|{p["kick"]}'
        line = p["line"]
        clean = [b for b in p.get("books", []) if clean_book(b)]
        at = [b for b in clean if b.get("line") == line]
        po, pu = med([b.get("over") for b in at]), med([b.get("under") for b in at])
        if po is None and (p.get("bestOver") or {}).get("line") == line and valid_price(p["bestOver"].get("price")):
            po = p["bestOver"].get("price")
        if pu is None and (p.get("bestUnder") or {}).get("line") == line and valid_price(p["bestUnder"].get("price")):
            pu = p["bestUnder"].get("price")

        h = hist["props"].setdefault(key, [])
        if not h or h[-1][1:] != [line, po, pu]:
            h.append([stamp, line, po, pu])
            changed += 1
            if len(h) > 16:
                del h[1 : len(h) - 15]  # keep opener + latest 15

        # Per-book history powers "Lagging" and "Just moved" tags in the +EV tab
        bh = hist["books"].setdefault(key, {})
        for b in clean:
            title = b["title"]
            pt = [b["line"], b.get("over"), b.get("under")]
            arr = bh.setdefault(title, [])
            if not arr or arr[-1][1:] != pt:
                arr.append([stamp, pt[0], pt[1], pt[2]])
                bk_changed += 1
                if len(arr) > 12:
                    del arr[1 : len(arr) - 11]  # keep opener + latest 11

    cutoff = now - timedelta(days=2)
    hist["props"] = {k: v for k, v in hist["props"].items() if ts(k.rsplit("|", 1)[1]) > cutoff}
    hist["books"] = {k: v for k, v in hist["books"].items() if ts(k.rsplit("|", 1)[1]) > cutoff}
    hist["updated"] = now.isoformat(timespec="seconds")
    json.dump(hist, open("lines.json", "w"), separators=(",", ":"))
    print(f"lines.json: {changed} consensus updates, {bk_changed} book updates, tracking {len(hist['props'])} props ({len(hist['books'])} with book history)")


if __name__ == "__main__":
    main()
