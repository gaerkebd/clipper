"""Word-timed captions as an ASS subtitle file (rendered by ffmpeg's libass, so no extra tools).

Each word gets its own event: the whole 2-3 word chunk is shown and the spoken word is highlighted.
Several styles exist so consecutive clips don't share one template look.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from .transcribe import Word


@dataclass(frozen=True)
class CapStyle:
    name: str
    font: str
    size: int
    accent: str      # ASS colour &HAABBGGRR
    outline: int
    upper: bool
    margin_v: int    # distance from bottom; TikTok's caption/buttons cover roughly the bottom 400 px


STYLES = {
    "bold_yellow": CapStyle("bold_yellow", "Arial Black", 100, "&H0000D4FF", 7, True, 560),
    "clean_white": CapStyle("clean_white", "Verdana", 94, "&H00FFE500", 6, False, 600),
    "green_pop": CapStyle("green_pop", "Impact", 118, "&H005AFF3C", 7, True, 540),
}


def _ts(t: float) -> str:
    t = max(0.0, t)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def _clean(s: str) -> str:
    return s.replace("\\", "/").replace("{", "(").replace("}", ")").replace("\n", " ")


def chunk_words(words: Sequence[Word], per_line: int = 3, max_chars: int = 20, gap: float = 0.45) -> list[list[Word]]:
    chunks: list[list[Word]] = []
    cur: list[Word] = []
    for w in words:
        chars = sum(len(x.text) + 1 for x in cur) + len(w.text)
        if cur and (len(cur) >= per_line or chars > max_chars or w.start - cur[-1].end > gap):
            chunks.append(cur)
            cur = []
        cur.append(w)
    if cur:
        chunks.append(cur)
    return chunks


def build_ass(words: Sequence[Word], style: CapStyle, hook: str | None = None, hook_s: float = 2.8,
              per_line: int = 3, width: int = 1080, height: int = 1920, hook_font: str = "Arial Black",
              margin_v: int | None = None) -> str:
    mv = margin_v if margin_v is not None else style.margin_v
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{style.font},{style.size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,{style.outline},2,2,70,70,{mv},1
Style: Hook,{hook_font},62,&H00FFFFFF,&H00FFFFFF,&H28000000,&H00000000,-1,0,0,0,100,100,0,0,3,18,0,8,90,90,230,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    if hook:
        h = _clean(hook.upper() if style.upper else hook)
        lines.append(f"Dialogue: 1,{_ts(0)},{_ts(hook_s)},Hook,,0,0,0,,{{\\fad(120,200)}}{h}")
    chunks = chunk_words(words, per_line=per_line)
    for ci, ch in enumerate(chunks):
        nxt = chunks[ci + 1][0].start if ci + 1 < len(chunks) else ch[-1].end + 0.6
        chunk_end = min(ch[-1].end + 0.25, nxt)
        texts = [_clean(w.text.upper() if style.upper else w.text) for w in ch]
        for wi, w in enumerate(ch):
            start = w.start
            end = ch[wi + 1].start if wi + 1 < len(ch) else chunk_end
            if end <= start:
                end = start + 0.08
            parts = [(f"{{\\c{style.accent}\\fscx108\\fscy108}}{t}{{\\r}}" if j == wi else t)
                     for j, t in enumerate(texts)]
            pop = "{\\fad(40,0)}" if wi == 0 else ""
            lines.append(f"Dialogue: 0,{_ts(start)},{_ts(end)},Cap,,0,0,0,,{pop}{' '.join(parts)}")
    return head + "\n".join(lines) + "\n"
