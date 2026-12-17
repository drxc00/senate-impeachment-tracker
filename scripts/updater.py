#!/usr/bin/env python3
"""Vote tracker updater for the Senate impeachment tracker page.

Reads the public Rappler tracker (no model cost), writes data.json, and keeps
polling until every senator has voted.
"""
import html, json, os, re, sys, time, urllib.request
from datetime import datetime, timezone, timedelta
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
SITE = os.path.abspath(os.environ.get("SITE_DIR", os.path.dirname(HERE)))
DATA = os.path.join(SITE, "data.json")
SRC = "https://www.rappler.com/philippines/how-senator-judges-voted-sara-duterte-impeachment-trial/"
NAMES = ["Bam Aquino", "Alan Peter Cayetano", "Pia Cayetano", "JV Ejercito", "Chiz Escudero",
         "Bong Go", "Risa Hontiveros", "Panfilo Lacson", "Lito Lapid", "Imee Marcos",
         "Robin Padilla", "Kiko Pangilinan", "Tito Sotto", "Erwin Tulfo", "Raffy Tulfo",
         "Joel Villanueva", "Camille Villar", "Mark Villar", "Migz Zubiri", "Sherwin Gatchalian"]
NEEDED, TOTAL = 14, 20  # court's ruling: 14 of 20 eligible senator-judges
INTERVAL = int(os.environ.get("INTERVAL", "30"))
PHT = timezone(timedelta(hours=8))
try:
    PHOTOS = {c["name"]: c["path"] for c in json.load(open(os.path.join(HERE, "photo-credits.json")))}
except Exception:
    PHOTOS = {}


def log(*a):
    print(datetime.now(PHT).strftime("%H:%M:%S"), *a, flush=True)


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def tally():
    t = re.sub(r"<script.*?</script>|<style.*?</style>", "", fetch(SRC), flags=re.S)
    t = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", t)))
    i = t.find("Here is how the senator-judges voted")
    j = t.find("Rappler.com", i)
    if i < 0 or j < 0:
        raise ValueError("tracker section not found")
    seg = t[i:j]
    pos = [(seg.find(n + ":"), n) for n in NAMES]
    if any(p < 0 for p, _ in pos):
        raise ValueError("missing names: %s" % [n for p, n in pos if p < 0])
    pos.sort()
    c: dict[str, Any] = {"guilty": 0, "notGuilty": 0, "abstain": 0}
    people = []
    for k, (p, n) in enumerate(pos):
        end = pos[k + 1][0] if k + 1 < len(pos) else len(seg)
        v = seg[p + len(n) + 1:end].upper()
        vote = "pending"
        if "NOT GUILTY" in v or "ACQUIT" in v:
            vote = "notGuilty"
        elif "GUILTY" in v or "CONVICT" in v:
            vote = "guilty"
        elif "ABSTAIN" in v:
            vote = "abstain"
        if vote != "pending":
            c[vote] += 1
        people.append({"name": n, "vote": vote, "photo": PHOTOS.get(n, "")})
    c["_people"] = people
    return c


def decide(c):
    against = c["notGuilty"] + c["abstain"]
    if c["guilty"] >= NEEDED:
        return "YES"
    if against > TOTAL - NEEDED:
        return "NO"
    return "NOT_YET"


VOTED_AT = os.path.join(HERE, "voted_at.json")
EXPLAIN_SECS = 75  # senators usually vote at the END of their speech, so the next one is up soon after


def stand(people):
    """(onStand, nextUp, candidates). The last recorded voter stays 'on the floor' for EXPLAIN_SECS after
    their vote first appears on the tracker; after that the next pending senator is assumed to have the floor."""
    try:
        seen = json.load(open(VOTED_AT))
    except Exception:
        seen = {}
    now = time.time()
    changed, first_run = False, not seen
    for x in people:
        if x["vote"] != "pending" and x["name"] not in seen:
            seen[x["name"]] = now - 3600 if first_run else now  # first run: treat existing votes as old
            changed = True
    if changed:
        try:
            with open(VOTED_AT + ".tmp", "w") as f:
                json.dump(seen, f)
            os.replace(VOTED_AT + ".tmp", VOTED_AT)
        except OSError as e:
            log("could not save voted_at:", e)
    i = next((k for k, x in enumerate(people) if x["vote"] == "pending"), len(people))
    nxt = people[i]["name"] if i < len(people) else ""
    last = people[i - 1]["name"] if i > 0 else ""
    cands = [n for n in (last, nxt) if n]
    if last and now - seen.get(last, 0) < EXPLAIN_SECS:
        return last, nxt, cands
    return (nxt or last), nxt, cands


def write(data):
    tmp = DATA + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, DATA)


def main():
    last = None
    while True:
        try:
            c = tally()
            answer = decide(c)
            old = json.load(open(DATA))
            pending = TOTAL - c["guilty"] - c["notGuilty"] - c["abstain"]
            status = ("Votes so far: %d guilty, %d not guilty, %d abstain, %d still to vote. %d needed to convict."
                      % (c["guilty"], c["notGuilty"], c["abstain"], pending, NEEDED))
            if answer == "YES":
                status = "Conviction threshold reached by the tracker's count (%d of %d needed). Wait for the official pronouncement." % (c["guilty"], NEEDED)
            elif answer == "NO":
                status = "Conviction can no longer reach %d votes by the tracker's count. Wait for the official pronouncement." % NEEDED
            key = (c["guilty"], c["notGuilty"], c["abstain"])
            headline = old.get("headline", "")
            headline = {"YES": "The tracker's count has reached the %d votes needed to convict." % NEEDED,
                        "NO": "By the tracker's count, conviction can no longer reach %d votes." % NEEDED
                        }.get(answer, "The Senate is still voting.")
            last = key
            st = stand(c["_people"])
            write({"answer": answer, "headline": headline, "status": status,
                   "votes": {"guilty": c["guilty"], "notGuilty": c["notGuilty"], "needed": NEEDED},
                   "senators": c["_people"],
                   # Rappler records a vote when it is declared; the senator then keeps explaining.
                   # So "on the floor" = last recorded voter before the first pending name; "nextUp" = first pending.
                   "onStand": (st[0] if pending > 0 else ""),
                   "nextUp": (st[1] if pending > 0 else ""),
                   "candidates": (st[2] if pending > 0 else []),
                   "allVoted": pending == 0,
                   "lastChecked": datetime.now(PHT).isoformat(timespec="seconds"),
                   "source": {"label": "Rappler vote tracker", "url": SRC}})
            log(answer, {k: v for k, v in c.items() if k != "_people"})
            if pending == 0 and "--once" not in sys.argv:
                log("all senators voted; checking 3 more times then stopping")
                for _ in range(3):
                    time.sleep(INTERVAL)
                    c = tally(); log(decide(c), {k: v for k, v in c.items() if k != "_people"})
                break
        except Exception as e:
            log("error:", e)
        if "--once" in sys.argv:
            break
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
