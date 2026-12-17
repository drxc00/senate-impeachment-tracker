#!/usr/bin/env python3
"""Live 'who has the floor' watcher for the impeachment page.

Every 30 seconds: grab the last ~30 s of the Senate's official YouTube livestream audio,
transcribe it locally (faster-whisper, no API cost), store it in SQLite, then ask a
cheap text model which senator has the floor, using ONLY names spoken in the audio
(never faces). Writes live.json next to data.json.

Requires faster-whisper, numpy, yt-dlp and ffmpeg in your environment.
"""
import json, os, re, sqlite3, subprocess, sys, time, urllib.request
from datetime import datetime, timezone, timedelta
try:
    import numpy as np  # type: ignore[import-not-found]
    from faster_whisper import WhisperModel  # type: ignore[import-not-found]
except ImportError as exc:
    raise SystemExit("live_watch.py needs numpy and faster-whisper: pip install numpy faster-whisper") from exc

HERE = os.path.dirname(os.path.abspath(__file__))
SITE = os.path.abspath(os.environ.get("SITE_DIR", os.path.dirname(HERE)))
DATA, OUT = os.path.join(SITE, "data.json"), os.path.join(SITE, "live.json")
DB = os.environ.get("TLDR_DB", os.path.join(HERE, "tldr.db"))
YT = "https://www.youtube.com/watch?v=xiNxCHiX96E"  # Senate of the Philippines official stream
FF, YTDLP = os.environ.get("FFMPEG", "ffmpeg"), os.environ.get("YTDLP", "yt-dlp")
PHT = timezone(timedelta(hours=8))
INTERVAL = 30  # target seconds per cycle (work time included)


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


def save(p, obj):
    tmp = p + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def audio():
    u = subprocess.run([YTDLP, "-g", "-f", "best[height<=360]/best", YT],
                       capture_output=True, text=True, timeout=90).stdout.split()
    if not u:
        raise RuntimeError("stream url not found (stream may have ended)")
    pl = urllib.request.urlopen(u[0], timeout=30).read().decode()
    segs = [l for l in pl.splitlines() if l and not l.startswith("#")][-15:]
    ts = b"".join(urllib.request.urlopen(s, timeout=30).read() for s in segs)
    raw = subprocess.run([FF, "-loglevel", "error", "-i", "pipe:0", "-vn", "-f", "s16le", "-ac", "1", "-ar", "16000", "-"],
                         input=ts, capture_output=True, timeout=60).stdout
    return np.frombuffer(raw, np.int16).astype(np.float32) / 32768


def ask(names, transcript):
    cfg = llm_config()
    if not cfg:
        log("LLM not configured; set LLM_BASE_URL, LLM_API_KEY and LLM_MODEL or LLM_MODELS")
        return None, ""
    base, key, models = cfg
    prompt = ("You read an automatic transcript (Filipino/English, may contain errors) of the last few minutes of the "
              "Philippine Senate impeachment court livestream, oldest first. Senator-judges: %s.\n"
              "1) Who has the floor RIGHT NOW (at the END of the transcript)? Answer a name from the list ONLY if the "
              "transcript names them (e.g. the presiding officer calls 'Senator X', or they say their name). If unsure, null.\n"
              "2) One neutral sentence (max 25 words, English) on what is happening right now. No opinions.\n"
              "3) Does one of the listed senators CLEARLY declare their own verdict vote on the article of impeachment "
              "in the transcript (e.g. 'I vote guilty', 'not guilty', 'nagkasala', 'hindi nagkasala', 'I abstain')? "
              "Not a vote on a motion, not quoting someone else. If not clearly, null.\n"
              'Reply as JSON only: {"speaker": "Name or null", "evidence": "short quote from transcript or empty", "now": "sentence", '
              '"vote": {"name": "Name", "vote": "GUILTY|NOT GUILTY|ABSTAIN", "quote": "exact words"} or null}\n\n'
              "TRANSCRIPT:\n%s" % (", ".join(names), transcript))
    for model in models:
        body = {"model": model, "max_tokens": 2000, "temperature": 0.1,
                "messages": [{"role": "user", "content": prompt}]}
        req = urllib.request.Request(base + "/chat/completions", data=json.dumps(body).encode(),
                                     headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                c = (json.load(r)["choices"][0]["message"].get("content") or "").strip()
            c = c[c.find("{"):c.rfind("}") + 1]
            d = json.loads(c)
            return d, model
        except Exception as e:
            log("model", model, "failed:", str(e)[:120])
    return None, ""



def name_heard(name, names, ctx):
    """True if a part of `name` (4+ letters) that no other candidate shares appears in the transcript.
    Whisper often garbles surnames (e.g. 'Camille A.' for Camille Villar), so the first name counts too."""
    low = ctx.lower()
    others = {w.lower().strip(".,") for n in names if n != name for w in n.split()}
    toks = [w.lower().strip(".,") for w in name.split()]
    toks = [w for w in toks if len(w) >= 4 and w not in others] or [toks[-1]]
    return any(re.search(r"\b%s\b" % re.escape(w), low) for w in toks)

def main():
    whisper_kwargs = {"device": "cpu", "compute_type": "int8", "cpu_threads": 4}
    if os.environ.get("WHISPER_MODELS_DIR"):
        whisper_kwargs["download_root"] = os.environ["WHISPER_MODELS_DIR"]
    whisper = WhisperModel(os.environ.get("WHISPER_MODEL", "small"), **whisper_kwargs)
    con = sqlite3.connect(DB, timeout=10)
    con.execute("CREATE TABLE IF NOT EXISTS live_chunks (id INTEGER PRIMARY KEY, at TEXT, text TEXT)")
    con.execute("CREATE TABLE IF NOT EXISTS live_reads (id INTEGER PRIMARY KEY, at TEXT, speaker TEXT, evidence TEXT, "
                "now TEXT, model TEXT)")
    start, decided_at, fails = time.time(), None, 0
    heard = None  # last vote heard live: {name, vote, quote, at, ts}
    VMAP = {"GUILTY": "guilty", "NOT GUILTY": "notGuilty", "NOT_GUILTY": "notGuilty", "ABSTAIN": "abstain"}
    while True:
        t0 = time.time()
        try:
            data = json.load(open(DATA))
            names = [p["name"] for p in data.get("senators", [])]
            # only the senator who just voted or the one called next can plausibly have the floor;
            # this stops mentions like "Tama po ba, Senator X?" from naming the wrong person
            cands = [n for n in (data.get("candidates") or []) if n in names]
            names = cands or names
            if data.get("allVoted"):  # listen until the last senator has voted, then 15 more minutes
                decided_at = decided_at or time.time()
            a = audio()
            segs, _ = whisper.transcribe(a, beam_size=1, vad_filter=True, language="tl")
            text = " ".join(s.text.strip() for s in segs).strip()
            now = datetime.now(PHT).isoformat(timespec="seconds")
            con.execute("INSERT INTO live_chunks(at, text) VALUES (?, ?)", (now, text))
            con.commit()
            rows = con.execute("SELECT text FROM live_chunks ORDER BY id DESC LIMIT 8").fetchall()[::-1]
            ctx = "\n".join(r[0] for r in rows if r[0])
            d, model = ask(names, ctx) if ctx else (None, "")
            spk = d.get("speaker") if d else None
            ev = (d.get("evidence") or "") if d else ""
            if spk not in names:
                spk = None
            if spk and not name_heard(spk, names, ctx):
                spk = None  # a distinguishing part of the name must actually appear in the transcript
            hv = (d or {}).get("vote") if isinstance((d or {}).get("vote"), dict) else None
            if hv:
                hn, hk, hq = hv.get("name"), VMAP.get(str(hv.get("vote", "")).upper().strip()), str(hv.get("quote") or "")
                surname_ok = hn in names and name_heard(hn, names, ctx)
                quote_ok = hq and hq.lower()[:40] in ctx.lower()
                word_ok = any(w in ctx.lower() for w in ("guilty", "nagkasala", "abstain", "abstention"))
                if hk and surname_ok and quote_ok and word_ok:
                    if not heard or heard["name"] != hn or heard["vote"] != hk:
                        log("heard vote:", hn, hk, "|", hq[:80])
                    heard = {"name": hn, "vote": hk, "quote": hq[:160], "at": now, "ts": time.time()}
            if heard and time.time() - heard["ts"] > 15 * 60:
                heard = None
            out = {"updated": now, "speaker": spk, "evidence": ev[:160] if spk else "",
                   "now": ((d or {}).get("now") or "")[:220], "stream": YT,
                   "heard": ({k: heard[k] for k in ("name", "vote", "quote", "at")} if heard else None)}
            con.execute("INSERT INTO live_reads(at, speaker, evidence, now, model) VALUES (?,?,?,?,?)",
                        (now, spk, out["evidence"], out["now"], model))
            con.commit()
            save(OUT, out)
            log("speaker:", spk, "|", out["now"][:90], "|", model)
            fails = 0
        except Exception as e:
            fails += 1
            log("error:", str(e)[:200])
            if fails >= 10:
                log("too many errors; stopping")
                break
        if "--once" in sys.argv or time.time() - start > 5 * 3600 or (decided_at and time.time() - decided_at > 900):
            break
        time.sleep(max(3, INTERVAL - (time.time() - t0)))
    con.close()


if __name__ == "__main__":
    main()
