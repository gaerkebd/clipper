"""Editor agent: candidate window -> transcript -> packaging -> captions -> 9:16 mp4 in the review queue."""
from __future__ import annotations

import dataclasses
import hashlib
import json
from pathlib import Path
from typing import Any, Callable

from .. import db, packager
from ..config import Config
from . import captions, render
from .transcribe import Word, transcribe


def _pick(options: list[str], key: str) -> str:
    """Deterministic rotation: the same clip always gets the same look, neighbours differ."""
    return options[int(hashlib.sha1(key.encode()).hexdigest(), 16) % len(options)]


def edit(cfg: Config, key: str, ranks: list[int], layout: str | None = None, hook: str | None = None,
         transcriber: Callable[..., list[Word]] | None = None, log=print) -> list[dict[str, Any]]:
    ec, pc = cfg["editor"], cfg["packager"]
    work = cfg.data_dir / "vods" / key
    cand = json.loads((work / "candidates.json").read_text(encoding="utf-8"))
    by_rank = {c["rank"]: c for c in cand["candidates"]}
    streamer_cfg = {**pc, "streamer": pc.get("streamer") or (cand.get("meta") or {}).get("channel") or ""}
    tx = transcriber or (lambda wav, s, e: transcribe(wav, s, e, ec["whisper_model"], ec["whisper_compute"],
                                                       ec.get("language") or None))
    conn = db.connect(cfg.data_dir)
    results = []
    for rank in ranks:
        c = by_rank.get(rank)
        if not c:
            log(f"[editor] no candidate #{rank} for {key}")
            continue
        clip_id = f"{key}_{rank:02d}"
        out_dir = cfg.data_dir / "out" / clip_id
        out_dir.mkdir(parents=True, exist_ok=True)

        log(f"[editor] #{rank}: transcribing {c['end_s'] - c['start_s']:.0f}s locally ({ec['whisper_model']})")
        words = tx(Path(cand["audio"]), c["start_s"], c["end_s"])
        peak_rel = c["peak_s"] - c["start_s"]
        pkg = packager.package(words, peak_rel, streamer_cfg, Config.secret("ANTHROPIC_API_KEY"), log=log)
        if hook:
            pkg["hook"] = hook

        style = captions.STYLES[_pick(ec["caption_styles"], clip_id + "s")]
        fonts = ec.get("fonts") or {}
        if fonts.get(style.name):
            style = dataclasses.replace(style, font=fonts[style.name])
        lay = layout or _pick(ec["layouts"], clip_id + "l")
        # For cam_top, place captions near the bottom of the top-half cam zone (~880px from top)
        mv_override = 1920 - 880 if lay == "cam_top" else None
        (out_dir / "subs.ass").write_text(
            captions.build_ass(words, style, pkg["hook"] if ec.get("hook_overlay", True) else None,
                               ec["hook_seconds"], ec["words_per_line"],
                               hook_font=fonts.get("hook", "Arial Black"), margin_v=mv_override), encoding="utf-8")
        mp4 = render.render(cfg.tool(cfg["ingest"]["ffmpeg"]), Path(cand["video"]), c["start_s"], c["end_s"],
                            out_dir / "clip.mp4", lay, ec.get("facecam"), ec["crf"], ec["preset"],
                            ec.get("loudnorm", True), log=log)
        meta = {"clip_id": clip_id, "vod": key, "rank": rank, "start_s": c["start_s"], "end_s": c["end_s"],
                "score": c["score"], "features": c["features"], "layout": lay, "caption_style": style.name,
                **pkg, "file": str(mp4), "posted": False, "tiktok_url": None, "created": db.utcnow()}
        (out_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        (out_dir / "post.txt").write_text(pkg["post_text"] + "\n", encoding="utf-8")
        conn.execute("INSERT OR REPLACE INTO clips (clip_id, vod_id, rank, layout, caption_style, hook, post_text, "
                     "file, created) VALUES (?,?,?,?,?,?,?,?,?)",
                     (clip_id, key, rank, lay, style.name, pkg["hook"], pkg["post_text"], str(mp4), meta["created"]))
        conn.commit()
        results.append(meta)
        log(f"[editor] ready: {mp4}\n          post text: {pkg['post_text']}")
    return results
