"""Local speech-to-text with word timestamps (faster-whisper, CPU int8). Free; the model downloads once."""
from __future__ import annotations

import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np


@dataclass
class Word:
    start: float  # seconds, relative to the clip start
    end: float
    text: str


_MODEL = None
_MODEL_KEY = None


def _model(size: str, compute: str, device: str = "auto"):
    global _MODEL, _MODEL_KEY
    if _MODEL is None or _MODEL_KEY != (size, compute, device):
        from faster_whisper import WhisperModel
        dev = device
        if device == "auto":
            try:
                import ctranslate2
                dev = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
            except Exception:  # noqa: BLE001
                dev = "cpu"
        _MODEL = WhisperModel(size, device=dev, compute_type=compute if dev == "cpu" else "float16")
        _MODEL_KEY = (size, compute, device)
    return _MODEL


def read_window(wav_path: Path, start: float, end: float) -> np.ndarray:
    with wave.open(str(wav_path), "rb") as w:
        sr = w.getframerate()
        w.setpos(int(start * sr))
        frames = w.readframes(int((end - start) * sr))
    return np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0


def transcribe(wav_path: Path, start: float, end: float, size: str = "small", compute: str = "int8",
               language: str | None = "en") -> list[Word]:
    audio = read_window(wav_path, start, end)
    segs, _ = _model(size, compute).transcribe(
        audio, language=language, word_timestamps=True, vad_filter=True,
        condition_on_previous_text=False, beam_size=5)
    words: list[Word] = []
    for s in segs:
        for w in s.words or []:
            t = w.word.strip()
            if t:
                words.append(Word(float(w.start), float(w.end), t))
    return words
