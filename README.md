# Senate Impeachment Tracker

Static page for the final result of the Philippine Senate impeachment trial: conviction on Article II, 15 guilty, 4 not guilty, 1 abstain (14 needed), per-senator votes, and short TL;DRs from each senator's explanation video.

**Site:** https://senate.drxco.dev

## What's in this repo

| Path | What it is |
|---|---|
| `index.html` | Final static result page with inline CSS and JavaScript; no frameworks or external libraries |
| `data.json` | Final result, judgment, vote counts, per-senator votes, and source |
| `tldr.json` | Per-senator TL;DRs and explanation videos |
| `img/` | Senator photos from Wikimedia Commons (see credits) |
| `scripts/updater.py` | Original live tracker poller, kept for reference (not used by the final page) |
| `scripts/tldr.py` | Finds explanation videos, reads their transcripts, and asks an LLM for neutral summaries |
| `scripts/live_watch.py` | Original live floor watcher, kept for reference (not used by the final page) |
| `scripts/photo-credits.json` | Photo sources and license notes |

## Run the page locally

```bash
python3 -m http.server 8000
# open http://localhost:8000
```

The page reads `data.json` and `tldr.json` once on load.

## Updating the vote tracker

```bash
python3 scripts/updater.py            # poll every INTERVAL seconds (default 30)
python3 scripts/updater.py --once     # one update, then exit
```

`updater.py` needs no API key. It reads the public Rappler tracker and writes `data.json`. The parser is tied to the tracker article's text layout, so it may need updating if Rappler changes the page.

## Configuration

All scripts default to the repository root as the site folder. Override with environment variables when the files live elsewhere.

| Variable | Used by | Default | Purpose |
|---|---|---|---|
| `SITE_DIR` | all scripts | repo root | Folder containing `data.json`, `tldr.json`, and `img/` |
| `INTERVAL` | `updater.py` | `30` | Seconds between tracker checks |
| `YTDLP` | `tldr.py`, `live_watch.py` | `yt-dlp` | Path to the yt-dlp executable |
| `FFMPEG` | `live_watch.py` | `ffmpeg` | Path to the ffmpeg executable |
| `TLDR_DB` | `tldr.py`, `live_watch.py` | `scripts/tldr.db` | Shared SQLite database for transcript and summary state |
| `LLM_BASE_URL` | `tldr.py`, `live_watch.py` | none | OpenAI-compatible API base URL |
| `LLM_API_KEY` | `tldr.py`, `live_watch.py` | none | API key for that endpoint |
| `LLM_MODEL` or `LLM_MODELS` | `tldr.py`, `live_watch.py` | none | One model name, or a comma-separated fallback list |
| `WHISPER_MODEL` | `live_watch.py` | `small` | faster-whisper model size |
| `WHISPER_MODELS_DIR` | `live_watch.py` | library default | Where faster-whisper stores downloaded models |

## TL;DR finder

```bash
pip install yt-dlp
export LLM_BASE_URL="https://api.example.com/v1"
export LLM_API_KEY="..."
export LLM_MODELS="model-a,model-b"
python3 scripts/tldr.py --once
```

The finder searches trusted Philippine news channels on YouTube, downloads auto-generated captions, asks the configured model for a neutral one or two sentence summary, and asks it separately which verdict the senator declares in the video. A summary is kept off the page if the video vote disagrees with the tracker. Results are stored in `scripts/tldr.db` and exported to `tldr.json`.

## Live floor watcher (optional)

```bash
pip install yt-dlp faster-whisper numpy
# ffmpeg must also be installed
python3 scripts/live_watch.py --once
```

Every 30 seconds it grabs the last few seconds of the Senate's official livestream audio, transcribes it locally with faster-whisper, and asks the configured model for a neutral one-line update and who has the floor. It only considers names actually spoken in the transcript and senators in `candidates` from `data.json`. It stops 15 minutes after all senators have voted, or after 5 hours at most.

## Notes and limitations

- `data.json` is the final December 17, 2026 snapshot; `lastChecked` records the tracker's final check and the source link is included.
- TL;DRs are automatic summaries of video transcripts and can miss nuance. Each entry links to the senator's video.
- The live tracker scripts under `scripts/` are retained for reference; the published page is static and does not poll or refresh.
- Photos come from Wikimedia Commons. See `scripts/photo-credits.json`; check each file's license before reusing it.
- Model names, endpoints, and API keys are configured through environment variables and are not stored in this repository.
