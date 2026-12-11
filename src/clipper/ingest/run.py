"""Ingest: VOD + chat + community clips + loudness -> fused highlight score -> ranked clip windows."""
from __future__ import annotations

import json
import math
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path
from typing import Any

import numpy as np

from .. import db
from ..config import Config
from ..twitch import Helix, parse_duration, parse_ts
from . import audio, chat, download, fuse


def community_clip_signal(helix: Helix, vod_id: str, n_bins: int, bin_s: float, log=print) -> np.ndarray:
    """Clips viewers already made from this VOD, placed at their vod_offset, weighted by log views."""
    sig = np.zeros(n_bins)
    v = helix.video(vod_id)
    if not v:
        log(f"[ingest] VOD {vod_id} not found on Helix; skipping community clips")
        return sig
    start = parse_ts(v["created_at"])
    end = start + timedelta(seconds=parse_duration(v["duration"]) + 600)
    clips = helix.clips(v["user_id"], start, end)
    used = 0
    for c in clips:
        if str(c.get("video_id")) != str(vod_id) or c.get("vod_offset") is None:
            continue
        # vod_offset is where the clip starts; the moment is usually near its end
        center = float(c["vod_offset"]) + float(c.get("duration", 30)) * 0.7
        i = int(center // bin_s)
        if 0 <= i < n_bins:
            sig[i] += 1.0 + math.log1p(float(c.get("view_count", 0)))
            used += 1
    log(f"[ingest] {used} community clips mapped onto the VOD timeline")
    return sig


def run_ingest(cfg: Config, vod_id: str | None = None, video: Path | None = None, chat_file: Path | None = None,
               skip_download: bool = False, meta: dict[str, Any] | None = None, log=print) -> dict[str, Any]:
    ic = cfg["ingest"]
    bin_s = float(ic["bin_s"])
    work = cfg.data_dir / "vods" / (vod_id or Path(video).stem)
    work.mkdir(parents=True, exist_ok=True)

    # 1. Acquire
    if video is None:
        if not vod_id:
            raise ValueError("give a Twitch VOD id or --video")
        video = download.download_vod(cfg.tool(ic["twitch_downloader_cli"]), cfg.tool(ic["ffmpeg"]), vod_id, work, log=log)
    if chat_file is None and vod_id and not skip_download:
        chat_file = download.download_chat(cfg.tool(ic["twitch_downloader_cli"]), vod_id, work, log=log)
    wav = download.extract_audio(cfg.tool(ic["ffmpeg"]), Path(video), work, log=log)

    # 2. Signals
    loud = audio.loudness_db(wav, bin_s)
    n_bins = len(loud)
    signals: dict[str, np.ndarray] = {"loudness": loud}
    if chat_file:
        msgs = chat.load_chat(Path(chat_file))
        log(f"[ingest] {len(msgs):,} chat messages")
        signals.update(chat.chat_signals(msgs, n_bins, bin_s, ic["emotes"], ic["chat_lag_s"]))
    cid, csec = Config.secret("TWITCH_CLIENT_ID"), Config.secret("TWITCH_CLIENT_SECRET")
    if vod_id and cid and csec:
        try:
            signals["community_clips"] = community_clip_signal(Helix(cid, csec), vod_id, n_bins, bin_s, log)
        except Exception as e:  # noqa: BLE001
            log(f"[ingest] community clips unavailable: {e}")

    # 3. Fuse + pick
    score, zs = fuse.fuse(signals, ic["weights"], int(ic["smooth_s"] / bin_s))
    windows = fuse.pick_windows(score, zs, loud, bin_s, ic["peaks"])
    log(f"[ingest] {len(windows)} candidate windows from {n_bins * bin_s / 3600:.2f} h "
        f"(signals: {', '.join(zs)})")

    # 4. Persist
    key = vod_id or Path(video).stem
    conn = db.connect(cfg.data_dir)
    ts = db.utcnow()
    conn.execute("DELETE FROM candidates WHERE vod_id=?", (key,))
    for w in windows:
        conn.execute("INSERT INTO candidates VALUES (?,?,?,?,?,?,?,?)",
                     (key, w["rank"], w["start_s"], w["end_s"], w["peak_s"], w["score"],
                      json.dumps(w["features"]), ts))
    conn.commit()
    out = {"vod": key, "video": str(video), "audio": str(wav), "duration_s": n_bins * bin_s,
           "signals": list(zs), "meta": meta or {}, "candidates": windows}
    (work / "candidates.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    np.savez_compressed(work / "signals.npz", score=score, **{k: v for k, v in signals.items()})
    out["path"] = str(work / "candidates.json")
    return out


def cut_preview(cfg: Config, key: str, rank: int, log=print) -> Path:
    """Fast stream-copy cut of one candidate for eyeballing (the Editor agent does the real 9:16 render)."""
    work = cfg.data_dir / "vods" / key
    cand = json.loads((work / "candidates.json").read_text(encoding="utf-8"))
    w = next(c for c in cand["candidates"] if c["rank"] == rank)
    out = work / f"preview_{rank:02d}.mp4"
    ff = cfg.tool(cfg["ingest"]["ffmpeg"])
    subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-ss", str(w["start_s"]),
                    "-i", cand["video"], "-t", str(w["end_s"] - w["start_s"]), "-c", "copy", str(out)],
                   check=True)
    log(f"[ingest] preview -> {out}")
    return out
