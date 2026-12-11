"""Fuse per-second signals into a highlight score, pick peaks, and turn them into clip windows."""
from __future__ import annotations

from typing import Any

import numpy as np
from scipy.ndimage import uniform_filter1d
from scipy.signal import find_peaks


def robust_z(x: np.ndarray) -> np.ndarray:
    """Median/MAD z-score: one 10,000-message raid doesn't flatten the rest of the VOD."""
    med = np.median(x)
    mad = np.median(np.abs(x - med)) * 1.4826
    if mad < 1e-9:
        sd = x.std()
        return (x - x.mean()) / sd if sd > 1e-9 else np.zeros_like(x)
    return (x - med) / mad


def fuse(signals: dict[str, np.ndarray], weights: dict[str, float], smooth_bins: int) -> tuple[np.ndarray, dict]:
    n = min(len(v) for v in signals.values())
    total = np.zeros(n)
    zs: dict[str, np.ndarray] = {}
    for name, x in signals.items():
        w = weights.get(name, 0.0)
        if w == 0 or x[:n].max() == x[:n].min():
            continue
        z = np.clip(robust_z(uniform_filter1d(x[:n].astype(float), max(1, smooth_bins))), -3, 8)
        zs[name] = z
        total += w * z
    return total, zs


def pick_windows(score: np.ndarray, zs: dict[str, np.ndarray], loud: np.ndarray | None,
                 bin_s: float, p: dict[str, Any]) -> list[dict[str, Any]]:
    dist = max(1, int(p["min_distance_s"] / bin_s))
    peaks, props = find_peaks(score, distance=dist, height=np.percentile(score, 90))
    order = np.argsort(props["peak_heights"])[::-1][: p["top_k"]]
    n = len(score)
    base_loud = np.median(loud) if loud is not None and len(loud) else None
    out = []
    for rank, k in enumerate(order, 1):
        pk = int(peaks[k])
        start = max(0, pk - int(p["pre_roll_s"] / bin_s))
        end = min(n - 1, pk + int(p["post_roll_s"] / bin_s))
        # extend the tail while the room is still loud (the reaction), up to max length
        if base_loud is not None:
            limit = min(n - 1, start + int(p["max_len_s"] / bin_s))
            while end < limit and end < len(loud) and loud[end] > base_loud + 6:
                end += 1
        end = min(end, start + int(p["max_len_s"] / bin_s))
        if (end - start) * bin_s < p["min_len_s"]:
            end = min(n - 1, start + int(p["min_len_s"] / bin_s))
        out.append({
            "rank": rank, "peak_s": pk * bin_s, "start_s": start * bin_s, "end_s": end * bin_s,
            "score": round(float(score[pk]), 3),
            "features": {name: round(float(z[pk]), 3) for name, z in zs.items()},
        })
    return out
