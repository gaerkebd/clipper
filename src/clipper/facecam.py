"""Automatic facecam detection.

Two modes:
  1. VOD mode (detect):        samples N frames from a video, aggregates AI detections.
  2. Screenshot mode (detect_from_image): runs AI on a single static screenshot — instant.

Both modes support an *approval gate*: before writing to config.yaml the detected region is
saved as two PNGs (cropped facecam + annotated full frame) and you are prompted to confirm.

Recommended Ollama model: qwen2-vl:7b  (or qwen2.5-vl:7b if you have it)
  ollama pull qwen2-vl:7b

Usage (from code):
    coords = detect(cfg, video_path, log=print)              # VOD sampling
    coords = detect_from_image(cfg, screenshot, log=print)   # single image

Returned dict (and what gets written to config.yaml):
    {"x": 0.012, "y": 0.250, "w": 0.172, "h": 0.320}  — fractions of source frame
"""
from __future__ import annotations

import base64
import json
import re
import shutil
import statistics
import subprocess
import tempfile
from pathlib import Path


def _prompt(width: int, height: int) -> str:
    return f"""This is a {width}x{height} pixel screenshot from a gaming livestream.

Find the streamer's webcam overlay (facecam). It is typically:
- A small rectangular or circular window showing the streamer's face or upper body
- Positioned in one of the screen corners (most often bottom-left or bottom-right)
- 10–30% of the total frame width
- Has a visible border, circular mask, or background that separates it from the gameplay

Return ONLY a JSON object — no explanation, no markdown, just the raw JSON:
  If a facecam is clearly visible: {{"found": true, "x": <left px>, "y": <top px>, "w": <width px>, "h": <height px>}}
  If no facecam is visible:        {{"found": false}}

All coordinate values must be integers in pixels (the image is {width}x{height})."""


def _probe_video_info(ffprobe: str, video: Path) -> dict:
    """Return duration, width, height via ffprobe."""
    r = subprocess.run(
        [ffprobe, "-v", "quiet", "-print_format", "json",
         "-show_format", "-show_streams", str(video)],
        capture_output=True, text=True, check=True
    )
    data = json.loads(r.stdout)
    duration = float(data["format"]["duration"])
    # Find the first video stream for dimensions
    width, height = 1920, 1080  # sensible fallback
    for s in data.get("streams", []):
        if s.get("codec_type") == "video":
            width = int(s["width"])
            height = int(s["height"])
            break
    return {"duration": duration, "width": width, "height": height}


def _extract_frames(ffmpeg: str, video: Path, timestamps: list[float], out_dir: Path) -> list[Path]:
    """Extract one JPEG frame per timestamp."""
    frames = []
    for i, t in enumerate(timestamps):
        out = out_dir / f"frame_{i:02d}.jpg"
        subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
             "-ss", f"{t:.3f}", "-i", str(video),
             "-frames:v", "1", "-update", "1", "-q:v", "2", str(out)],
            check=True
        )
        if out.exists():
            frames.append(out)
    return frames


def _to_b64(path: Path) -> str:
    return base64.standard_b64encode(path.read_bytes()).decode()


def _parse_json(text: str) -> dict | None:
    """Extract the first JSON object from model output."""
    m = re.search(r"\{.*?\}", text, re.DOTALL)
    if not m:
        return None
    try:
        return json.loads(m.group())
    except json.JSONDecodeError:
        return None


def _normalize(result: dict, width: int, height: int) -> dict:
    """Convert pixel coordinates to 0–1 fractions."""
    return {
        "found": result.get("found", True),
        "x": round(float(result["x"]) / width, 4),
        "y": round(float(result["y"]) / height, 4),
        "w": round(float(result["w"]) / width, 4),
        "h": round(float(result["h"]) / height, 4),
    }


def _call_anthropic(key: str, model: str, b64_image: str, width: int, height: int) -> dict | None:
    import anthropic
    prompt = _prompt(width, height)
    msg = anthropic.Anthropic(api_key=key).messages.create(
        model=model,
        max_tokens=128,
        messages=[{
            "role": "user",
            "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64_image}},
                {"type": "text", "text": prompt},
            ]
        }]
    )
    result = _parse_json(msg.content[0].text.strip())
    if result and result.get("found") and all(k in result for k in ("x", "y", "w", "h")):
        return _normalize(result, width, height)
    return result  # may be {"found": false}


def _call_ollama(url: str, model: str, b64_image: str, width: int, height: int, log=print) -> dict | None:
    import httpx
    # Quick connectivity check before sending the (large) image payload
    try:
        httpx.get(f"{url}/api/tags", timeout=5).raise_for_status()
    except Exception:
        raise RuntimeError(
            f"Cannot reach Ollama at {url}.\n"
            "  Start it with:  ollama serve\n"
            "  Then verify:    ollama list"
        )
    
    log("Connection to ollama success")
    prompt = _prompt(width, height)
    # Vision models are slow — 5 min is generous but safe on CPU/integrated GPU
    r = httpx.post(f"{url}/api/chat", json={
        "model": model,
        "stream": False,
        "messages": [{"role": "user", "content": prompt, "images": [b64_image]}],
        "options": {"temperature": 0.0, "seed": 42},
    }, timeout=600)
    r.raise_for_status()
    result = _parse_json(r.json()["message"]["content"].strip())
    if result and result.get("found") and all(k in result for k in ("x", "y", "w", "h")):
        return _normalize(result, width, height)
    return result


def _filter_outliers(results: list[dict], threshold: float = 0.12) -> list[dict]:
    """
    Remove results that deviate from the median by more than `threshold` on any axis.
    With 6 frames a single bad detection can skew the median — this keeps only the
    consistent cluster.
    """
    good = [r for r in results if r.get("found") and all(k in r for k in ("x", "y", "w", "h"))]
    if len(good) < 2:
        return good
    for key in ("x", "y", "w", "h"):
        med = statistics.median(r[key] for r in good)
        good = [r for r in good if abs(r[key] - med) <= threshold]
    return good


def _aggregate(results: list[dict]) -> dict:
    """Median of consistent detections after outlier removal."""
    filtered = _filter_outliers(results)
    if not filtered:
        raise RuntimeError(
            "No consistent facecam detections across frames. "
            "The model may not see a clear webcam overlay — check that the facecam is visible "
            "in the video, or adjust the timestamp sampling range."
        )
    return {k: round(statistics.median(r[k] for r in filtered), 4) for k in ("x", "y", "w", "h")}


def _probe_image_dims(ffprobe: str, image: Path) -> tuple[int, int]:
    """Return (width, height) of a still image using ffprobe."""
    r = subprocess.run(
        [ffprobe, "-v", "quiet", "-print_format", "json", "-show_streams", str(image)],
        capture_output=True, text=True, check=True,
    )
    data = json.loads(r.stdout)
    for s in data.get("streams", []):
        if s.get("width"):
            return int(s["width"]), int(s["height"])
    return 1920, 1080  # fallback


def _save_facecam_previews(ffmpeg: str, source: Path, coords: dict,
                            width: int, height: int,
                            out_dir: Path, stem: str, log=print) -> tuple[Path, Path]:
    """Save two preview PNGs for manual approval:
      • <stem>_facecam_crop.png       — just the cropped facecam region
      • <stem>_facecam_annotated.png  — full frame with a green box drawn around the region
    """
    ff = shutil.which(ffmpeg) or ffmpeg
    px = int(coords["x"] * width)
    py = int(coords["y"] * height)
    pw = max(1, int(coords["w"] * width))
    ph = max(1, int(coords["h"] * height))

    crop_path = out_dir / f"{stem}_facecam_crop.png"
    subprocess.run(
        [ff, "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
         "-vf", f"crop={pw}:{ph}:{px}:{py}", str(crop_path)],
        check=True,
    )

    ann_path = out_dir / f"{stem}_facecam_annotated.png"
    subprocess.run(
        [ff, "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
         "-vf", f"drawbox=x={px}:y={py}:w={pw}:h={ph}:color=lime@0.9:t=4",
         str(ann_path)],
        check=True,
    )

    log(f"[facecam] crop preview    → {crop_path}")
    log(f"[facecam] annotated frame → {ann_path}")
    return crop_path, ann_path


def _run_approval_gate(out_dir: Path, stem: str, coords: dict, log=print) -> bool:
    """Display preview paths, optionally open them, and prompt the user to approve."""
    import platform
    crop = out_dir / f"{stem}_facecam_crop.png"
    ann  = out_dir / f"{stem}_facecam_annotated.png"

    log("")
    log("[facecam] ── APPROVAL GATE ──────────────────────────────────────────")
    log(f"[facecam] Detected: x={coords['x']}, y={coords['y']}, "
        f"w={coords['w']}, h={coords['h']}")
    log(f"[facecam] Open these to confirm the region is correct:")
    log(f"[facecam]   annotated frame → {ann}")
    log(f"[facecam]   cropped facecam → {crop}")
    log("[facecam] ─────────────────────────────────────────────────────────")

    # Try to open in Windows Explorer (WSL) so the user can see the PNG immediately
    if "microsoft" in platform.uname().release.lower() and shutil.which("explorer.exe"):
        for f in (ann, crop):
            try:
                win = subprocess.run(
                    ["wslpath", "-w", str(f)], capture_output=True, text=True,
                ).stdout.strip()
                subprocess.run(["explorer.exe", win])
            except Exception:  # noqa: BLE001
                pass
    elif shutil.which("xdg-open"):
        try:
            subprocess.run(["xdg-open", str(ann)])
        except Exception:  # noqa: BLE001
            pass

    answer = input("\n[facecam] Write these coords to config.yaml? [y/N]: ").strip().lower()
    return answer in ("y", "yes")


def _update_config_yaml(config_path: Path, coords: dict) -> None:
    """Replace the editor.facecam line in config.yaml in-place."""
    text = config_path.read_text(encoding="utf-8")
    new_line = (f"  facecam: {{x: {coords['x']:.3f}, y: {coords['y']:.3f}, "
                f"w: {coords['w']:.3f}, h: {coords['h']:.3f}}}"
                f"   # auto-detected by clipper facecam")
    text = re.sub(r"^  facecam:.*$", new_line, text, flags=re.MULTILINE)
    config_path.write_text(text, encoding="utf-8")


def detect(cfg, video: Path, log=print, approval_gate: bool = True) -> dict:
    """
    Detect the facecam region in *video*, write the result back to config.yaml, and
    return the detected {x, y, w, h} fractions.

    If *approval_gate* is True (default), the detected region is saved as two preview
    PNGs and you are prompted to confirm before config.yaml is updated.

    Config keys used (editor.facecam_detect):
        backend      : "anthropic" | "ollama"  (auto: anthropic if key set, else ollama)
        model        : Anthropic vision model
        ollama_model : Ollama vision model  (recommended: qwen2-vl:7b)
        ollama_url   : Ollama base URL      (falls back to packager.ollama_url)
        frames       : frames to sample     (default 6)
        auto         : run automatically in `clipper auto` pipeline (default false)
    """
    from .config import Config

    ec = cfg["editor"]
    fc_cfg = ec.get("facecam_detect") or {}
    ffmpeg = cfg.tool(cfg["ingest"]["ffmpeg"])
    ffprobe = shutil.which("ffprobe") or "ffprobe"
    n_frames = int(fc_cfg.get("frames", 6))

    anthropic_key = Config.secret("ANTHROPIC_API_KEY")
    backend = fc_cfg.get("backend") or ("anthropic" if anthropic_key else "ollama")

    if backend == "anthropic":
        model = fc_cfg.get("model") or "claude-haiku-4-5-20251001"
        if not anthropic_key:
            raise RuntimeError("ANTHROPIC_API_KEY not set. Add it to .env or set facecam_detect.backend: ollama")
        ollama_url = None
    else:
        model = fc_cfg.get("ollama_model") or fc_cfg.get("model") or "qwen2-vl:7b"
        ollama_url = (fc_cfg.get("ollama_url")
                      or cfg.get("packager", {}).get("ollama_url", "http://localhost:11434"))

    log(f"[facecam] probing {video.name}...")
    info = _probe_video_info(ffprobe, video)
    duration, vid_w, vid_h = info["duration"], info["width"], info["height"]
    log(f"[facecam] {vid_w}x{vid_h}, {duration:.0f}s — sampling {n_frames} frames via {backend}/{model}")

    # Sample between 15%–85% to avoid intros/outros
    step = (duration * 0.70) / max(n_frames - 1, 1)
    timestamps = [duration * 0.15 + step * i for i in range(n_frames)]

    # Create backup dir before entering the temp dir so we can copy a frame out for previews
    backup_dir = cfg.data_dir / "facecam"
    backup_dir.mkdir(parents=True, exist_ok=True)
    preview_src = backup_dir / f"{video.stem}_preview_frame.jpg"

    with tempfile.TemporaryDirectory(prefix="clipper_facecam_") as tmp:
        frames = _extract_frames(ffmpeg, video, timestamps, Path(tmp))
        if not frames:
            raise RuntimeError("ffmpeg produced no frames — check the video path.")

        raw_results: list[dict] = []
        first_confident_frame: Path | None = None
        for i, frame in enumerate(frames):
            b64 = _to_b64(frame)
            try:
                if backend == "anthropic":
                    result = _call_anthropic(anthropic_key, model, b64, vid_w, vid_h)
                else:
                    result = _call_ollama(ollama_url, model, b64, vid_w, vid_h)
                log(f"[facecam]   frame {i + 1}/{len(frames)}: {result}")
                if result:
                    raw_results.append(result)
                    if first_confident_frame is None and result.get("found"):
                        first_confident_frame = frame
            except Exception as e:  # noqa: BLE001
                log(f"[facecam]   frame {i + 1} error: {e}")

        # Copy a representative frame out before the temp dir is deleted
        src_frame = first_confident_frame or frames[len(frames) // 2]
        shutil.copy2(src_frame, preview_src)

    confident = sum(1 for r in raw_results if r.get("found"))
    coords = _aggregate(raw_results)
    log(f"[facecam] consensus ({confident}/{len(raw_results)} confident, after outlier filter): {coords}")

    if approval_gate:
        _save_facecam_previews(ffmpeg, preview_src, coords, vid_w, vid_h, backup_dir, video.stem, log)
        if not _run_approval_gate(backup_dir, video.stem, coords, log):
            raise RuntimeError(
                "Facecam detection rejected. Run `clipper facecam` again or set "
                "editor.facecam manually in config.yaml."
            )

    backup = {
        "video": str(video), "backend": backend, "model": model,
        "video_width": vid_w, "video_height": vid_h,
        "frames_analyzed": len(raw_results), "frames_confident": confident,
        "per_frame": raw_results, "final": coords,
    }
    backup_file = backup_dir / f"{video.stem}_facecam.json"
    backup_file.write_text(json.dumps(backup, indent=2), encoding="utf-8")
    log(f"[facecam] backup → {backup_file}")

    _update_config_yaml(cfg.root / "config.yaml", coords)
    log(f"[facecam] config.yaml updated: editor.facecam = {coords}")
    return coords


def detect_from_image(cfg, image: Path, log=print, approval_gate: bool = True) -> dict:
    """
    Detect the facecam region from a single static screenshot instead of sampling a VOD.
    Much faster — useful when you have a clean reference frame.

    If *approval_gate* is True (default), saves preview PNGs and prompts for confirmation
    before writing to config.yaml.
    """
    from .config import Config

    ec = cfg["editor"]
    fc_cfg = ec.get("facecam_detect") or {}
    ffmpeg = cfg.tool(cfg["ingest"]["ffmpeg"])
    ffprobe = shutil.which("ffprobe") or "ffprobe"

    anthropic_key = Config.secret("ANTHROPIC_API_KEY")
    backend = fc_cfg.get("backend") or ("anthropic" if anthropic_key else "ollama")

    if backend == "anthropic":
        model = fc_cfg.get("model") or "claude-haiku-4-5-20251001"
        if not anthropic_key:
            raise RuntimeError("ANTHROPIC_API_KEY not set. Add it to .env or set facecam_detect.backend: ollama")
        ollama_url = None
    else:
        model = fc_cfg.get("ollama_model") or fc_cfg.get("model") or "qwen2-vl:7b"
        ollama_url = (fc_cfg.get("ollama_url")
                      or cfg.get("packager", {}).get("ollama_url", "http://localhost:11434"))

    img_w, img_h = _probe_image_dims(ffprobe, image)
    log(f"[facecam] image: {image.name} ({img_w}x{img_h}), backend: {backend}/{model}")

    b64 = _to_b64(image)
    try:
        if backend == "anthropic":
            result = _call_anthropic(anthropic_key, model, b64, img_w, img_h)
        else:
            result = _call_ollama(ollama_url, model, b64, img_w, img_h)
    except Exception as e:
        raise RuntimeError(f"AI detection failed: {e}") from e

    log(f"[facecam] result: {result}")

    if not result or not result.get("found"):
        raise RuntimeError(
            "No facecam detected in the image. The AI did not find a webcam overlay — "
            "try a frame where the facecam is clearly visible."
        )

    coords = {k: result[k] for k in ("x", "y", "w", "h")}

    backup_dir = cfg.data_dir / "facecam"
    backup_dir.mkdir(parents=True, exist_ok=True)

    if approval_gate:
        _save_facecam_previews(ffmpeg, image, coords, img_w, img_h, backup_dir, image.stem, log)
        if not _run_approval_gate(backup_dir, image.stem, coords, log):
            raise RuntimeError(
                "Facecam detection rejected. Run `clipper facecam --image` again or "
                "set editor.facecam manually in config.yaml."
            )

    backup = {
        "image": str(image), "backend": backend, "model": model,
        "image_width": img_w, "image_height": img_h,
        "result": result, "final": coords,
    }
    backup_file = backup_dir / f"{image.stem}_facecam.json"
    backup_file.write_text(json.dumps(backup, indent=2), encoding="utf-8")
    log(f"[facecam] backup → {backup_file}")

    _update_config_yaml(cfg.root / "config.yaml", coords)
    log(f"[facecam] config.yaml updated: editor.facecam = {coords}")
    return coords