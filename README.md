# clipper v1.1 — free, local clipping pipeline (Ubuntu / WSL)

One TikTok account, streamer/gaming clips. Everything runs on your PC; nothing here needs a paid service.

```
Scout ─► Preparer ─► Ingest ─► Editor ─► Packager ─► review queue ─► you post on TikTok ─► log views
(Content  (campaign   (VOD +    (9:16 +    (hook +     (data/out/)     (tiktok.com/upload)   (clipper views)
 Rewards)  brief +     chat)     captions)  caption)
           VOD list)
```

| Agent | What it does | Tools (all free) |
| --- | --- | --- |
| Scout | Ranks Content Rewards campaigns: rate > $1/1K, budget left, saturation | httpx, BeautifulSoup |
| Preparer | Deep-reads a chosen campaign: requirements, restrictions, finds streamers/channels, discovers recent VODs | httpx, BeautifulSoup, Twitch Helix API |
| Ingest | Downloads a Twitch/YouTube/Kick VOD + chat, scores every second, ranks clip windows | TwitchDownloaderCLI, yt-dlp, ffmpeg |
| Editor | Cuts each window to 1080×1920, burns in word-by-word captions + a hook line | faster-whisper (local), ffmpeg/libass |
| Packager | Writes the hook, caption and hashtags | template (default) or Ollama (local LLM) |

Optional later: Claude API (better copy), Twitch app keys (community-clip signal), Higgsfield (covers).

## Setup (Ubuntu on WSL2)

```bash
unzip /mnt/c/Users/<you>/Downloads/clipper-v1.1.zip -d ~     # keep the repo in the Linux filesystem, not /mnt/c
cd ~/clipper && bash scripts/setup_wsl.sh                    # apt packages, fonts, Deno, TwitchDownloaderCLI, venv, tests
source .venv/bin/activate                                    # every new terminal
```

`clipper open <clip_id>` opens a clip's folder in Windows Explorer so you can drag the mp4 into tiktok.com/upload.
Windows-native still works: `pip install -e .`, put `TwitchDownloaderCLI.exe` in `bin\`.

## Commands

```powershell
clipper doctor                                   # check tools
clipper scout run --no-llm                       # rank campaigns -> data/scout_report_latest.json
clipper prepare <CAMPAIGN_ID>                    # deep-read brief, find channels, discover VODs -> data/prepare_<id>.json
clipper auto --campaign <CAMPAIGN_ID>            # prepare + ingest top VOD + render top 5 clips (fully automatic)
clipper auto https://www.youtube.com/watch?v=ID  # ingest + render top 5 clips from a URL
clipper auto 2612345678 --top 8                  # same for a Twitch VOD id
clipper ingest url <URL>  |  clipper ingest twitch <VOD_ID>   # ingest only
clipper edit <VOD_KEY> 1-5 [--layout blur|blur_zoom|split] [--hook "text"]
clipper queue                                    # clips waiting for you
clipper open <CLIP_ID>                           # open the clip folder in Windows Explorer
clipper posted <CLIP_ID> <TIKTOK_URL> --campaign kai-gta
clipper reject <CLIP_ID>
clipper views <CLIP_ID> 15400 --at 24h
```

Clips land in `data/out/<VOD>_<rank>/clip.mp4` with `post.txt` (paste into TikTok) and `meta.json`.

## Settings (config.yaml)

* `preparer.vod_lookback_days` — how far back to search each channel for VODs (default 14).
* `preparer.min_vod_hours` — skip VODs shorter than this; `1.0` skips highlights/clips.
* `preparer.follow_external_links` — follow Twitch/YouTube/Kick links from the campaign page to find more channels.
* `packager.streamer`, `packager.required_tags` — fill from the campaign brief.
* `editor.facecam` — set `{x, y, w, h}` (fractions of the frame) to enable the `split` layout.
* `editor.whisper_model` — `small` by default; `base` is faster, `medium` more accurate.
* `ingest.peaks` — clip length limits (12–58 s) and how many candidates to keep.

## Tests

`pytest -q` (14 tests: parser, scoring, signal fusion, captions, packager, all three layouts).
