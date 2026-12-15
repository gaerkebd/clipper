"""ffmpeg 9:16 renders. Layouts:

  blur       full gameplay frame, centred, over a blurred, darkened copy of itself
  blur_zoom  gameplay cropped to fill more of the screen (good for faces / IRL)
  split      facecam on top, gameplay below (needs editor.facecam set per streamer)

Captions are burned in with libass from subs.ass in the clip folder (ffmpeg runs with cwd there,
which avoids Windows drive-letter escaping in the filter graph).
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

W, H = 1080, 1920


def filter_graph(layout: str, facecam: dict | None = None, subs: str | None = "subs.ass") -> str:
    tail = (f",ass={subs}" if subs else "") + ",setsar=1,format=yuv420p[v]"
    bg = (f"[a]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,boxblur=8:2,"
          f"scale={W}:{H},eq=brightness=-0.08[bg]")
    if layout == "blur":
        return (f"[0:v]split=2[a][b];{bg};[b]scale={W}:-2[fg];"
                f"[bg][fg]overlay=(W-w)/2:(H-h)/2-120{tail}")
    if layout == "blur_zoom":
        return (f"[0:v]split=2[a][b];{bg};[b]scale=-2:960,crop={W}:960[fg];"
                f"[bg][fg]overlay=(W-w)/2:(H-h)/2-120{tail}")
    if layout == "split":
        if not facecam:
            raise ValueError("split layout needs editor.facecam {x,y,w,h} (fractions of the source frame)")
        x, y, w, h = (float(facecam[k]) for k in ("x", "y", "w", "h"))
        cam_h, game_h = 700, H - 700
        return (f"[0:v]split=2[c][g];"
                f"[c]crop=iw*{w}:ih*{h}:iw*{x}:ih*{y},scale={W}:{cam_h}:force_original_aspect_ratio=increase,"
                f"crop={W}:{cam_h}[cam];"
                f"[g]crop=ih*{W}/{game_h}:ih:(iw-ih*{W}/{game_h})/2:0,scale={W}:{game_h}[game];"
                f"[cam][game]vstack=inputs=2{tail}")
    if layout == "cam_top":
        if not facecam:
            raise ValueError("cam_top layout needs editor.facecam {x,y,w,h} (fractions of the source frame)")
        x, y, w, h = (float(facecam[k]) for k in ("x", "y", "w", "h"))
        cam_h = H // 2   # 960 px — top zone for the facecam
        game_h = H - cam_h  # 960 px — bottom zone for gameplay
        # Normalized x of the facecam's right edge — gameplay crop starts here.
        game_x = round(x + w, 4)
        # Use split=3 so each path (cam-fg, cam-bg, game) gets its own independent decoded
        # copy.  Sharing a split=2 and then re-splitting caused ffmpeg to leak the full frame
        # into the blurred-background node, which is why gameplay was visible on the left.
        return (
            f"[0:v]split=3[c1][c2][g];"
            # Foreground: crop facecam, scale to fit preserving AR — will be narrower than W
            f"[c1]crop=iw*{w}:ih*{h}:iw*{x}:ih*{y},"
            f"scale={W}:{cam_h}:force_original_aspect_ratio=decrease[cam_fg];"
            # Background: same crop, scale+fill to cover full cam zone, heavy blur+dim
            # so it's unambiguously soft backdrop and not recognisable game content
            f"[c2]crop=iw*{w}:ih*{h}:iw*{x}:ih*{y},"
            f"scale={W}:{cam_h}:force_original_aspect_ratio=increase,"
            f"crop={W}:{cam_h},boxblur=40:3,eq=brightness=-0.25:saturation=0.4[cam_bg];"
            # Overlay the sharp cam centred on the blurred backdrop
            f"[cam_bg][cam_fg]overlay=(W-w)/2:(H-h)/2[cam_top_half];"
            # Gameplay: strip the facecam column, fill the bottom zone
            f"[g]crop=iw*(1-{game_x}):ih:iw*{game_x}:0,"
            f"scale={W}:{game_h}:force_original_aspect_ratio=increase,"
            f"crop={W}:{game_h}[game_half];"
            f"[cam_top_half][game_half]vstack=inputs=2{tail}"
        )
    raise ValueError(f"unknown layout {layout}")


def render(ffmpeg: str, video: Path, start: float, end: float, out: Path, layout: str,
           facecam: dict | None = None, crf: int = 20, preset: str = "veryfast", loudnorm: bool = True,
           log=print) -> Path:
    ff = shutil.which(ffmpeg) or ffmpeg
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}",
           "-i", str(Path(video).resolve()), "-filter_complex", filter_graph(layout, facecam),
           "-map", "[v]", "-map", "0:a:0?", "-r", "30",
           "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-movflags", "+faststart"]
    if loudnorm:
        cmd[cmd.index("-c:a"):cmd.index("-c:a")] = ["-af", "loudnorm=I=-14:TP=-1.5:LRA=11"]
    cmd.append(out.name)
    log(f"[editor] rendering {out.parent.name}/{out.name} ({layout}, {end - start:.0f}s)")
    subprocess.run(cmd, check=True, cwd=out.parent)
    return out


def still(ffmpeg: str, video: Path, t: float, out: Path, layout: str, facecam: dict | None = None) -> Path:
    """One rendered frame (for checking a layout before a full encode)."""
    ff = shutil.which(ffmpeg) or ffmpeg
    subs = "subs.ass" if (out.parent / "subs.ass").exists() else None
    subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{t:.3f}", "-i",
                    str(Path(video).resolve()), "-filter_complex", filter_graph(layout, facecam, subs),
                    "-map", "[v]", "-frames:v", "1", out.name], check=True, cwd=out.parent)
    return out
