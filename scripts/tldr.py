#!/usr/bin/env python3
"""Per-senator TL;DR for the impeachment page.

For each senator who has voted, find their vote-explanation video from a trusted
news channel on YouTube, read its captions, and ask an LLM for a short neutral
summary. One model call per senator, stored in a local SQLite database
(tldr.db). Writes tldr.json in the site directory.
"""
import glob, json, os, re, sqlite3, subprocess, sys, tempfile, time, urllib.request
from datetime import datetime, timezone, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
SITE = os.path.abspath(os.environ.get("SITE_DIR", os.path.dirname(HERE)))
DATA, OUT = os.path.join(SITE, "data.json"), os.path.join(SITE, "tldr.json")
DB = os.environ.get("TLDR_DB", os.path.join(HERE, "tldr.db"))
YTDLP = os.environ.get("YTDLP", "yt-dlp")
TRUSTED = ("GMA News", "Rappler", "ABS-CBN News", "ANC 24/7", "News5Everywhere", "INQUIRER.net", "The Philippine Star", "One News PH")
INTERVAL = 120
PHT = timezone(timedelta(hours=8))
# words that must appear in a video title to count as this senator
MATCH = {"Alan Peter Cayetano": ["alan peter", "apc"], "Pia Cayetano": ["pia"],
         "Erwin Tulfo": ["erwin"], "Raffy Tulfo": ["raffy"],
         "Camille Villar": ["camille"], "Mark Villar": ["mark villar"],
         "Panfilo Lacson": ["lacson"], "Tito Sotto": ["sotto"], "Migz Zubiri": ["zubiri"],
         "Imee Marcos": ["imee"], "Bam Aquino": ["aquino"], "JV Ejercito": ["ejercito"],
         "Chiz Escudero": ["escudero"], "Bong Go": ["bong go"], "Risa Hontiveros": ["hontiveros"],
         "Lito Lapid": ["lapid"], "Robin Padilla": ["padilla"], "Kiko Pangilinan": ["pangilinan"],
         "Joel Villanueva": ["villanueva"], "Sherwin Gatchalian": ["gatchalian"]}
VOTEWORDS = ("vote", "guilty", "convict", "acquit", "abstain", "mistrial", "explain")


def log(*a):
    print(datetime.now(PHT).strftime("%H:%M:%S"), *a, flush=True)


def llm_config():
    """Read OpenAI-compatible API settings from the environment."""
    base = os.environ.get("LLM_BASE_URL", "").rstrip("/")
    key = os.environ.get("LLM_API_KEY", "")
    models = [m.strip() for m in os.environ.get("LLM_MODELS", "").split(",") if m.strip()]
    if not models and os.environ.get("LLM_MODEL", "").strip():
        models = [os.environ["LLM_MODEL"].strip()]
    if not (base and key and models):
        return None
    return base, key, models


def load(p, d):
    try:
        return json.load(open(p))
    except Exception:
        return d


def save(p, obj):
    tmp = p + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def find_video(name):
    q = "ytsearch12:%s explains vote Sara Duterte impeachment" % name
    r = subprocess.run([YTDLP, "--flat-playlist", "--print", "%(id)s\t%(channel)s\t%(title)s", q],
                       capture_output=True, text=True, timeout=120)
    keys = MATCH.get(name, [name.split()[-1].lower()])
    for line in r.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        vid, ch, title = parts
        tl = title.lower()
        if ch not in TRUSTED or "live" in tl.split(":")[0] or "day " in tl or "archiv" in tl:
            continue
        if any(k in tl for k in keys) and any(w in tl for w in VOTEWORDS) and "duterte" in tl:
            return vid, ch, title
    return None


def transcript(vid):
    with tempfile.TemporaryDirectory() as d:
        subprocess.run([YTDLP, "--skip-download", "--write-auto-subs", "--write-subs",
                        "--sub-langs", "fil-orig,tl-orig,en-orig,fil,en", "--sub-format", "json3",
                        "-o", d + "/v", "https://www.youtube.com/watch?v=" + vid],
                       capture_output=True, text=True, timeout=180)
        files = sorted(glob.glob(d + "/*.json3"), key=lambda f: ("orig" not in f, f))
        if not files:
            return ""
        ev = json.load(open(files[0])).get("events", [])
        t = " ".join(s.get("utf8", "") for e in ev for s in e.get("segs", []))
        return re.sub(r"\s+", " ", t).strip()


def ask(prompt):
    cfg = llm_config()
    if not cfg:
        log("LLM not configured; set LLM_BASE_URL, LLM_API_KEY and LLM_MODEL or LLM_MODELS")
        return "", ""
    base, key, models = cfg
    for model in models:
        body = {"model": model, "max_tokens": 2000, "temperature": 0,
                "messages": [{"role": "user", "content": prompt}]}
        req = urllib.request.Request(base + "/chat/completions", data=json.dumps(body).encode(),
                                     headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                d = json.load(r)
            out = (d["choices"][0]["message"].get("content") or "").strip().strip('"')
            if out:
                return out, model
        except Exception as e:
            log("model", model, "failed:", e)
    return "", ""


VV = {"GUILTY": "Guilty", "NOT GUILTY": "Not guilty", "NOT_GUILTY": "Not guilty", "ABSTAIN": "Abstain"}


def video_vote(name, text):
    """Ask the LLM which verdict the senator declares in the video itself. Returns Guilty/Not guilty/Abstain/''."""
    words = text.split()
    text = " ".join(words[:1200] + (["..."] + words[-1300:] if len(words) > 2500 else words[1200:2500]))
    prompt = ("Below is an auto-generated caption transcript (Filipino/English, may contain errors) of a video of "
              "Philippine Senator %s in the impeachment trial of Vice President Sara Duterte.\n"
              "Question: on the article of impeachment itself (the verdict), what vote does the senator personally "
              "declare in this transcript: GUILTY, NOT GUILTY, or ABSTAIN? Filipino cues: 'nagkasala'/'guilty' = GUILTY, "
              "'hindi nagkasala'/'not guilty' = NOT GUILTY. Do not use the video title or outside knowledge. "
              "If the vote is on something else (for example a motion to archive or dismiss), or the transcript does "
              "not clearly state the verdict vote, answer UNCLEAR.\n"
              "Reply with exactly one of: GUILTY, NOT GUILTY, ABSTAIN, UNCLEAR\n\nTRANSCRIPT:\n%s" % (name, text))
    out, model = ask(prompt)
    out = out.upper().strip(" .*").splitlines()[-1].strip(" .*") if out else ""
    return VV.get(out, ""), model


def summarize(name, vote, text):
    cfg = llm_config()
    if not cfg:
        log("LLM not configured; skipping summary")
        return "", ""
    base, key, models = cfg
    words = text.split()
    text = " ".join(words[:2500])
    prompt = ("Below is an auto-generated caption transcript (Filipino/English, may contain errors) of Philippine "
              "Senator %s explaining their vote (recorded as: %s) in the impeachment trial of Vice President Sara Duterte.\n"
              "Write a neutral TL;DR in English, ONE or TWO sentences, max 35 words, stating only the main reasons the "
              "senator gave. Use only what is in the transcript. No opinions, no adjectives about the senator, no quotes "
              "you are not sure of. If the transcript does not clearly explain the reasons, reply exactly: UNCLEAR\n\n"
              "TRANSCRIPT:\n%s" % (name, vote, text))
    for model in models:
        body = {"model": model, "max_tokens": 2000, "temperature": 0.2,
                "messages": [{"role": "user", "content": prompt}]}
        req = urllib.request.Request(base + "/chat/completions", data=json.dumps(body).encode(),
                                     headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                d = json.load(r)
            out = (d["choices"][0]["message"].get("content") or "").strip().strip('"')
            if out:
                return out, model
        except Exception as e:
            log("model", model, "failed:", e)
    return "", ""


SCHEMA = """CREATE TABLE IF NOT EXISTS senators (
  name TEXT PRIMARY KEY, vote TEXT, tldr TEXT, video TEXT, channel TEXT, title TEXT,
  transcript TEXT, model TEXT, created_at TEXT, tried_at REAL DEFAULT 0, held INTEGER DEFAULT 0)"""
EXTRA = {"video_vote": "TEXT", "vote_check": "TEXT"}  # vote_check: match / mismatch / unclear


def db():
    con = sqlite3.connect(DB, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute(SCHEMA)
    have = {r[1] for r in con.execute("PRAGMA table_info(senators)")}
    for col, typ in EXTRA.items():
        if col not in have:
            con.execute("ALTER TABLE senators ADD COLUMN %s %s" % (col, typ))
    return con


def check_vote(con, n, vote, text):
    vv, model = video_vote(n, text)
    chk = "unclear" if not vv else ("match" if vv == vote else "mismatch")
    con.execute("UPDATE senators SET video_vote=?, vote_check=? WHERE name=?", (vv, chk, n))
    con.commit()
    log(n, "video vote:", vv or "unclear", "| tracker:", vote, "->", chk, "via", model)
    return chk


def publish(con):
    rows = con.execute("SELECT name, tldr, video, channel, video_vote, vote_check FROM senators "
                       "WHERE tldr IS NOT NULL AND tldr != '' AND held = 0 "
                       "AND coalesce(vote_check, '') != 'mismatch'").fetchall()
    pub = {r["name"]: {"tldr": r["tldr"], "video": r["video"], "channel": r["channel"],
                       "videoVote": r["video_vote"] or "", "check": r["vote_check"] or "unclear"} for r in rows}
    save(OUT, {"updated": datetime.now(PHT).isoformat(timespec="seconds"), "senators": pub})
    return pub


def run_once():
    data = load(DATA, {})
    labels = {"guilty": "Guilty", "notGuilty": "Not guilty", "abstain": "Abstain"}
    con = db()
    backfilled = False
    for p in data.get("senators", []):
        n, v = p.get("name"), p.get("vote")
        if v not in labels:
            continue
        con.execute("INSERT OR IGNORE INTO senators(name) VALUES (?)", (n,))
        con.execute("UPDATE senators SET vote=? WHERE name=?", (labels[v], n))
        row = con.execute("SELECT * FROM senators WHERE name=?", (n,)).fetchone()
        con.commit()  # never hold the write lock during network calls (live_watch shares this DB)
        if v == "abstain" and not row["tldr"]:
            continue  # the user only wants TL;DRs for senators who voted guilty / not guilty
        if row["tldr"] and row["vote_check"] is None:  # backfill older rows once
            text = row["transcript"]
            if not text and row["video"] and not backfilled:
                backfilled = True  # at most one caption download per cycle (YouTube rate limits)
                text = transcript(row["video"].rsplit("=", 1)[-1])
                if len(text.split()) >= 120:
                    con.execute("UPDATE senators SET transcript=? WHERE name=?", (text, n))
                    con.commit()
                else:
                    text = ""
            if text:
                check_vote(con, n, labels[v], text)
            continue
        if row["tldr"] or time.time() - (row["tried_at"] or 0) < 110:  # retry missing videos every cycle (2 min)
            con.commit()
            continue
        con.execute("UPDATE senators SET tried_at=? WHERE name=?", (time.time(), n))
        con.commit()
        found = find_video(n)
        if not found:
            log(n, "no video yet")
            continue
        vid, ch, title = found
        text = transcript(vid)
        if len(text.split()) < 120:
            log(n, "captions not ready", vid)
            continue
        tl, model = summarize(n, labels[v], text)
        if not tl or tl.upper().startswith("UNCLEAR") or len(tl) > 320:
            log(n, "summary unclear", vid)
            continue
        con.execute("UPDATE senators SET tldr=?, video=?, channel=?, title=?, transcript=?, model=?, created_at=? "
                    "WHERE name=?", (tl, "https://www.youtube.com/watch?v=" + vid, ch, title, text, model,
                                     datetime.now(PHT).isoformat(timespec="seconds"), n))
        con.commit()
        log(n, "tldr via", model, "from", ch, vid)
        check_vote(con, n, labels[v], text)
    pub = publish(con)
    held = {r[0] for r in con.execute("SELECT name FROM senators WHERE held = 1")}
    con.close()
    return data, pub, held


def main():
    # Keeps running after the verdict until every senator who voted has a TL;DR (or was held / hidden as a
    # mismatch). Once all votes are in it checks every 10 minutes, for at most 7 more days (safety limit).
    start, all_voted_at = time.time(), None
    while True:
        wait = INTERVAL
        try:
            data, pub, held = run_once()
            people = data.get("senators", [])
            voted = [p["name"] for p in people if p.get("vote") not in ("pending", "abstain")]
            if people and not any(p.get("vote") == "pending" for p in people):
                all_voted_at = all_voted_at or time.time()
                wait = 600
            con = sqlite3.connect(DB, timeout=10)
            hidden = {r[0] for r in con.execute("SELECT name FROM senators WHERE vote_check = 'mismatch'")}
            con.close()
            missing = [n for n in voted if n not in pub and n not in held and n not in hidden]
            if all_voted_at and not missing:
                log("all senators voted and every TL;DR is done; stopping")
                break
            if all_voted_at:
                log("all voted; still missing TL;DR:", ", ".join(missing) or "-")
        except Exception as e:
            log("error:", e)
        if "--once" in sys.argv or time.time() - start > 8 * 24 * 3600 or \
                (all_voted_at and time.time() - all_voted_at > 7 * 24 * 3600):
            log("time limit reached; stopping")
            break
        time.sleep(wait)

if __name__ == "__main__":
    main()
