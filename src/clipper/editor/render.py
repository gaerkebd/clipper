from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

W, H = 1080, 1920
MIN_CAM_H, MAX_CAM_H = 540, H // 2  # cam zone height range; gameplay gets the rest


# ---------------------------------------------------------------- geometry (all in source pixels)

def _even_floor(v: float) -> int:
    return int(v) // 2 * 2


def probe_size(ffprobe: str, video: Path) -> tuple[int, int]:
    out = subprocess.run(
        [shutil.which(ffprobe) or ffprobe, "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height,sample_aspect_ratio", "-of", "json", str(video)],
        check=True, capture_output=True, text=True).stdout
    s = json.loads(out)["streams"][0]
    sar = s.get("sample_aspect_ratio", "1:1")
    if sar not in ("1:1", "0:1", "N/A"):
        raise ValueError(f"{video} has non-square pixels (SAR {sar}); normalise it first")
    return int(s["width"]), int(s["height"])


def _raw_cam_box(facecam: dict, sw: int, sh: int) -> tuple[float, float, float, float]:
    x, y, w, h = (float(facecam[k]) for k in ("x", "y", "w", "h"))
    if not (0 <= x < 1 and 0 <= y < 1 and 0 < w <= 1 and 0 < h <= 1) or x + w > 1.001 or y + h > 1.001:
        # ffmpeg's crop silently clamps an out-of-frame box back inside the frame, which drags
        # neighbouring gameplay into the crop. Fail loudly instead.
        raise ValueError(f"facecam {facecam} leaves the frame; expected x,y,w,h fractions "
                         f"(is it stored as x1,y1,x2,y2?)")
    return x * sw, y * sh, w * sw, h * sh


def _fit_aspect(x, y, w, h, aspect: float, y_bias: float = 0.3):
    """Shrink (never grow) the box to exactly `aspect` (w/h). Width is trimmed evenly from both
    sides; height is trimmed mostly from the bottom so the head stays in frame."""
    if w / h > aspect:
        nw = h * aspect
        x, w = x + (w - nw) / 2, nw
    else:
        nh = w / aspect
        y, h = y + (h - nh) * y_bias, nh
    return x, y, w, h


def plan(facecam: dict, sw: int, sh: int, inset: float = 0.03, game_cx: float = 0.5,
         avoid_cam: bool = True, cam_mode: str = "auto", y_bias: float = 0.3) -> dict:
    """Work out every crop in integer source pixels. `inset` trims a fraction off each side of the
    cam box to drop the overlay border and rounded corners.

    cam_mode: "cover"   - trim the cam to the zone's shape and fill the zone edge to edge
              "contain" - show the whole cam at full zone height over a blurred copy of itself
              "auto"    - contain for portrait cams (w/h < 0.8), cover otherwise. Covering a tall
                          cam crops most of it away and upscales the rest ~3x."""
    rx, ry, rw, rh = _raw_cam_box(facecam, sw, sh)

    cx, cy, cw, ch = rx + rw * inset, ry + rh * inset, rw * (1 - 2 * inset), rh * (1 - 2 * inset)
    if cam_mode == "auto":
        cam_mode = "contain" if cw / ch < 0.8 else "cover"
    if cam_mode == "cover":
        # Zone height follows the cam's aspect; then trim the box to match it exactly.
        cam_h = _even_floor(min(MAX_CAM_H, max(MIN_CAM_H, W / (cw / ch))))
        cx, cy, cw, ch = _fit_aspect(cx, cy, cw, ch, W / cam_h, y_bias)
    elif cam_mode == "contain":
        cam_h = MAX_CAM_H
    else:
        raise ValueError(f"unknown cam_mode {cam_mode}")

    # Gameplay: a full-height strip at the bottom zone's aspect, centred on game_cx.
    game_h = H - cam_h
    gw, gh = sh * W / game_h, float(sh)
    if gw > sw:
        gw, gh = float(sw), sw * game_h / W
    gx = min(max(game_cx * sw - gw / 2, 0), sw - gw)
    if avoid_cam:  # slide the strip off the cam column if it still fits
        if rx + rw / 2 > sw / 2 and gx + gw > rx:
            gx = max(0.0, rx - gw)
        elif rx + rw / 2 <= sw / 2 and gx < rx + rw:
            gx = min(sw - gw, rx + rw)
    gy = (sh - gh) / 2

    ints = lambda *v: tuple(_even_floor(a) for a in v)
    return {
        "mode": cam_mode, "cam_h": cam_h, "game_h": game_h,
        "raw": tuple(round(a) for a in (rx, ry, rw, rh)),
        "cam": ints(cw, ch, cx, cy),     # crop=w:h:x:y
        "game": ints(gw, gh, gx, gy),
    }


# ---------------------------------------------------------------- filter graph

def filter_graph(layout: str, facecam: dict | None, src_size: tuple[int, int],
                 subs: str | None = "subs.ass", **plan_kw) -> str:
    tail = (f",ass={subs}" if subs else "") + ",setsar=1,format=yuv420p[v]"
    if layout != "cam_top":
        raise ValueError(f"unknown layout {layout}")
    if not facecam:
        raise ValueError("cam_top layout needs editor.facecam {x,y,w,h} (fractions of the source frame)")
    p = plan(facecam, *src_size, **plan_kw)
    cw, ch, cx, cy = p["cam"]
    gw, gh, gx, gy = p["game"]
    cam_h, crop_cam = p["cam_h"], f"crop={cw}:{ch}:{cx}:{cy}"
    game = f"[g]crop={gw}:{gh}:{gx}:{gy},scale={W}:{p['game_h']}:flags=lanczos,setsar=1[game];"
    if p["mode"] == "cover":
        return (
            f"[0:v]split=2[c][g];"
            f"[c]{crop_cam},scale={W}:{cam_h}:flags=lanczos,setsar=1[cam];"
            f"{game}[cam][game]vstack=inputs=2{tail}"
        )
    # contain: whole cam at full zone height, centred over a blurred, dimmed copy of the same crop.
    # The blur runs at quarter size (cheap) and is scaled back up.
    qw, qh = W // 4, cam_h // 4
    return (
        f"[0:v]split=3[c1][c2][g];"
        f"[c1]{crop_cam},scale={W}:{cam_h}:force_original_aspect_ratio=decrease:"
        f"force_divisible_by=2:flags=lanczos,setsar=1[fg];"
        f"[c2]{crop_cam},scale={qw}:{qh}:force_original_aspect_ratio=increase,crop={qw}:{qh},"
        f"boxblur=12:2,eq=brightness=-0.12:saturation=0.8,scale={W}:{cam_h},setsar=1[bg];"
        f"[bg][fg]overlay=(W-w)/2:(H-h)/2[cam];"
        f"{game}[cam][game]vstack=inputs=2{tail}"
    )


# ---------------------------------------------------------------- render + debug

def _ffprobe_for(ff: str) -> str:
    sibling = Path(ff).with_name("ffprobe")
    return str(sibling) if sibling.exists() else "ffprobe"


def render(ffmpeg: str, video: Path, start: float, end: float, out: Path, layout: str,
           facecam: dict | None = None, crf: int = 20, preset: str = "veryfast", loudnorm: bool = True,
           subs: str | None = "subs.ass", log=print, **plan_kw) -> Path:
    ff = shutil.which(ffmpeg) or ffmpeg
    video = Path(video).resolve()
    src = probe_size(_ffprobe_for(ff), video)
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}",
           "-i", str(video), "-filter_complex", filter_graph(layout, facecam, src, subs, **plan_kw),
           "-map", "[v]", "-map", "0:a:0?", "-r", "30",
           "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-movflags", "+faststart"]
    if loudnorm:
        cmd[cmd.index("-c:a"):cmd.index("-c:a")] = ["-af", "loudnorm=I=-14:TP=-1.5:LRA=11"]
    cmd.append(out.name)
    log(f"[editor] rendering {out.parent.name}/{out.name} ({layout}, {end - start:.0f}s, src {src[0]}x{src[1]})")
    subprocess.run(cmd, check=True, cwd=out.parent)
    return out


def still(ffmpeg: str, video: Path, t: float, out_png: Path, layout: str,
          facecam: dict | None = None, subs: str | None = None, log=print, **plan_kw) -> Path:
    """Render one PNG frame at time `t` with the full 9:16 layout applied.

    Captions are off by default (`subs=None`) so the preview shows the layout geometry cleanly.
    Pass `subs="subs.ass"` to include them."""
    ff = shutil.which(ffmpeg) or ffmpeg
    video = Path(video).resolve()
    src = probe_size(_ffprobe_for(ff), video)
    fg = filter_graph(layout, facecam, src, subs=subs, **plan_kw)
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-y",
           "-ss", f"{t:.3f}", "-i", str(video),
           "-filter_complex", fg,
           "-map", "[v]", "-frames:v", "1", str(out_png)]
    log(f"[editor] still frame t={t:.1f}s ({layout}, src {src[0]}x{src[1]})")
    subprocess.run(cmd, check=True)
    return out_png


def debug_frame(ffmpeg: str, video: Path, t: float, facecam: dict, out_png: Path, **plan_kw) -> Path:
    """One source frame with the boxes drawn on it: red = config box, green = actual cam crop,
    blue = gameplay crop. Run this whenever a streamer's box is new or looks wrong."""
    ff = shutil.which(ffmpeg) or ffmpeg
    video = Path(video).resolve()
    p = plan(facecam, *probe_size(_ffprobe_for(ff), video), **plan_kw)
    rx, ry, rw, rh = p["raw"]
    cw, ch, cx, cy = p["cam"]
    gw, gh, gx, gy = p["game"]
    vf = (f"drawbox={gx}:{gy}:{gw}:{gh}:color=blue:t=6,"
          f"drawbox={rx}:{ry}:{rw}:{rh}:color=red:t=6,"
          f"drawbox={cx}:{cy}:{cw}:{ch}:color=lime:t=3")
    subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{t:.3f}", "-i", str(video),
                    "-frames:v", "1", "-vf", vf, str(out_png)], check=True)
    return out_png



# ---------------------------------------------------------------- CLI
# python layout.py VOD --t 600                      (box from config.yaml -> editor.facecam)
# python layout.py VOD --t 600 --box 0.002,0.195,0.186,0.597
# python layout.py VOD --t 600 --render 10          (also renders a 10 s test clip)

if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Draw the facecam/gameplay crops on a VOD frame")
    ap.add_argument("video", type=Path)
    ap.add_argument("--t", type=float, default=60.0, help="timestamp in seconds")
    ap.add_argument("--box", help="x,y,w,h fractions; overrides the config")
    ap.add_argument("--config", type=Path, default=Path("config.yaml"))
    ap.add_argument("--mode", default="auto", choices=["auto", "contain", "cover"])
    ap.add_argument("--out", type=Path, default=Path("debug_frame.png"))
    ap.add_argument("--render", type=float, metavar="SECONDS", help="also render a test clip this long")
    ap.add_argument("--ffmpeg", default="ffmpeg")
    a = ap.parse_args()

    # Resolve paths relative to the config file's directory so the script can be
    # invoked from any working directory (e.g. python src/.../render.py data/... --config config.yaml)
    cfg_dir = a.config.resolve().parent
    video = a.video if a.video.is_absolute() else (cfg_dir / a.video).resolve()
    out_png = a.out if a.out.is_absolute() else Path.cwd() / a.out

    if a.box:
        facecam = dict(zip("xywh", map(float, a.box.split(","))))
    else:
        import yaml
        facecam = yaml.safe_load(a.config.read_text())["editor"]["facecam"]

    src = probe_size(_ffprobe_for(shutil.which(a.ffmpeg) or a.ffmpeg), video)
    print(f"source {src[0]}x{src[1]}  facecam {facecam}")
    print(plan(facecam, *src, cam_mode=a.mode))
    print("wrote", debug_frame(a.ffmpeg, video, a.t, facecam, out_png, cam_mode=a.mode))
    if a.render:
        clip_out = out_png.with_name(out_png.stem + "_clip.mp4")
        render(a.ffmpeg, video, a.t, a.t + a.render, clip_out, "cam_top", facecam,
               subs=None, loudnorm=False, cam_mode=a.mode)
        print("wrote", clip_out)