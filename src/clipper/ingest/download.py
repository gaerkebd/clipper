"""Acquire VODs + chat.

* Twitch: TwitchDownloaderCLI (video + full chat). Falls back to yt-dlp for the video if the CLI is missing.
* YouTube / Kick / anything yt-dlp supports: yt-dlp (video, plus YouTube live-chat replay when it exists).
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


def _which(name: str) -> str | None:
    return shutil.which(name) or (name if Path(name).exists() else None)


def _need(name: str) -> str:
    p = _which(name)
    if not p:
        raise FileNotFoundError(f"{name} not found. Install it or set its path in config.yaml.")
    return p


def download_url(url: str, out_dir: Path, max_height: int = 1080, log=print) -> dict:
    """Any yt-dlp URL -> {id, video, chat (or None), channel, title, platform}."""
    import yt_dlp

    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True}) as y:
        info = y.extract_info(url, download=False)
    vid = info["id"]
    base = {"id": vid, "channel": info.get("channel") or info.get("uploader"), "title": info.get("title"),
            "platform": info.get("extractor_key", "").lower(), "url": url}
    work = out_dir / vid
    work.mkdir(parents=True, exist_ok=True)
    video = work / f"{vid}.mp4"
    chat = work / f"{vid}.live_chat.json"
    opts = {
        "format": f"bv*[height<={max_height}][ext=mp4]+ba[ext=m4a]/bv*[height<={max_height}]+ba/b",
        "merge_output_format": "mp4",
        "outtmpl": str(work / "%(id)s.%(ext)s"),
        "writesubtitles": True,
        "subtitleslangs": ["live_chat"],
        "quiet": False,
        "noprogress": False,
    }
    if video.exists():
        log(f"[ingest] already on disk: {video}")
        return {**base, "video": video, "chat": chat if chat.exists() else None}
    log(f"[ingest] yt-dlp {url}")
    with yt_dlp.YoutubeDL(opts) as y:
        y.download([url])
    if not video.exists():  # merged into another container
        cands = sorted(work.glob(f"{vid}.*"), key=lambda p: p.stat().st_size, reverse=True)
        cands = [p for p in cands if p.suffix in {".mp4", ".mkv", ".webm"}]
        if not cands:
            raise FileNotFoundError(f"yt-dlp produced no video in {work}")
        video = cands[0]
    return {**base, "video": video, "chat": chat if chat.exists() else None}


def download_vod(cli: str, ffmpeg: str, vod_id: str, out_dir: Path, quality: str = "720p60",
                 log=print) -> Path:
    out = out_dir / f"{vod_id}.mp4"
    if out.exists():
        log(f"[ingest] VOD already on disk: {out}")
        return out
    if not _which(cli):
        log(f"[ingest] {cli} not found; downloading video with yt-dlp instead")
        return download_url(f"https://www.twitch.tv/videos/{vod_id}", out_dir.parent, max_height=720, log=log)["video"]
    cmd = [_need(cli), "videodownload", "--id", vod_id, "--quality", quality,
           "--ffmpeg-path", _need(ffmpeg), "-o", str(out)]
    log(f"[ingest] {' '.join(cmd)}")
    subprocess.run(cmd, check=True)
    return out


def download_chat(cli: str, vod_id: str, out_dir: Path, log=print) -> Path | None:
    out = out_dir / f"{vod_id}_chat.json"
    if out.exists():
        log(f"[ingest] chat already on disk: {out}")
        return out
    if not _which(cli):
        log(f"[ingest] {cli} not found: no Twitch chat signal for this VOD")
        return None
    cmd = [_need(cli), "chatdownload", "--id", vod_id, "-o", str(out)]
    log(f"[ingest] {' '.join(cmd)}")
    subprocess.run(cmd, check=True)
    return out


def extract_audio(ffmpeg: str, video: Path, out_dir: Path, sr: int = 16000, log=print) -> Path:
    """Mono 16 kHz WAV: what loudness and Whisper both want."""
    out = out_dir / (video.stem + "_16k.wav")
    if out.exists():
        return out
    cmd = [_need(ffmpeg), "-hide_banner", "-loglevel", "error", "-y", "-i", str(video),
           "-vn", "-ac", "1", "-ar", str(sr), "-c:a", "pcm_s16le", str(out)]
    log(f"[ingest] extracting audio -> {out.name}")
    subprocess.run(cmd, check=True)
    return out


def probe(video: Path) -> dict:
    ffprobe = shutil.which("ffprobe") or "ffprobe"
    r = subprocess.run([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height:format=duration", "-of", "json", str(video)],
                       capture_output=True, text=True, check=True)
    import json
    j = json.loads(r.stdout)
    s = (j.get("streams") or [{}])[0]
    return {"width": s.get("width"), "height": s.get("height"),
            "duration": float(j.get("format", {}).get("duration", 0))}
