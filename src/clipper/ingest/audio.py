"""Audio -> per-second loudness (dBFS RMS), streamed so a 6-hour VOD never sits in RAM at once."""
from __future__ import annotations

import wave
from pathlib import Path

import numpy as np


def loudness_db(wav_path: Path, bin_s: float = 1.0) -> np.ndarray:
    with wave.open(str(wav_path), "rb") as w:
        sr, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        if width != 2:
            raise ValueError("expected 16-bit PCM WAV (use extract_audio)")
        hop = int(sr * bin_s)
        out = []
        while True:
            frames = w.readframes(hop)
            if not frames:
                break
            x = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
            if ch > 1:
                x = x.reshape(-1, ch).mean(axis=1)
            rms = float(np.sqrt(np.mean(x * x))) if x.size else 0.0
            out.append(20 * np.log10(rms + 1e-6))
    return np.asarray(out)
