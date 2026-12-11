"""Chat -> per-second signals: message rate, unique chatters, emote bursts.

Accepts:
  * TwitchDownloaderCLI chat JSON  ({"comments": [{"content_offset_seconds", "commenter", "message"}]})
  * yt-dlp YouTube live_chat.json   (JSON lines with replayChatItemAction.videoOffsetTimeMsec)
  * a generic list of {"t": seconds, "user": str, "text": str}
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import numpy as np


def _twitch(j: dict) -> list[tuple[float, str, str]]:
    out = []
    for c in j.get("comments", []):
        t = c.get("content_offset_seconds")
        if t is None:
            continue
        who = c.get("commenter") or {}
        user = str(who.get("_id") or who.get("name") or who.get("display_name") or "")
        msg = c.get("message") or {}
        text = msg.get("body") if isinstance(msg, dict) else str(msg)
        if text is None and isinstance(msg, dict):
            text = "".join(fr.get("text", "") for fr in msg.get("fragments", []))
        out.append((float(t), user, text or ""))
    return out


def _yt_live_chat(lines: list[str]) -> list[tuple[float, str, str]]:
    out = []
    for line in lines:
        try:
            j = json.loads(line)
        except json.JSONDecodeError:
            continue
        rep = j.get("replayChatItemAction", {})
        t = rep.get("videoOffsetTimeMsec")
        for act in rep.get("actions", []):
            item = act.get("addChatItemAction", {}).get("item", {})
            r = item.get("liveChatTextMessageRenderer")
            if not r or t is None:
                continue
            user = r.get("authorExternalChannelId", "")
            runs = r.get("message", {}).get("runs", [])
            text = "".join(x.get("text") or x.get("emoji", {}).get("shortcuts", [""])[0] for x in runs)
            out.append((int(t) / 1000.0, user, text))
    return out


def load_chat(path: Path) -> list[tuple[float, str, str]]:
    raw = Path(path).read_text(encoding="utf-8")
    try:
        j = json.loads(raw)
    except json.JSONDecodeError:
        return _yt_live_chat(raw.splitlines())
    if isinstance(j, dict) and "comments" in j:
        return _twitch(j)
    if isinstance(j, list):
        return [(float(x["t"]), str(x.get("user", "")), str(x.get("text", ""))) for x in j]
    raise ValueError(f"Unrecognised chat format: {path}")


def chat_signals(msgs: list[tuple[float, str, str]], n_bins: int, bin_s: float,
                 emotes: list[str], lag_s: float) -> dict[str, np.ndarray]:
    """Per-bin message count, unique chatters, emote hits. Shifted back by lag_s (chat reacts late)."""
    rate = np.zeros(n_bins)
    emote = np.zeros(n_bins)
    users: list[set[str]] = [set() for _ in range(n_bins)]
    pat = re.compile(r"(?<!\S)(" + "|".join(re.escape(e) for e in emotes) + r")(?!\S)") if emotes else None
    for t, user, text in msgs:
        i = int((t - lag_s) // bin_s)
        if 0 <= i < n_bins:
            rate[i] += 1
            users[i].add(user)
            if pat:
                emote[i] += len(pat.findall(text))
    unique = np.array([len(u) for u in users], dtype=float)
    return {"chat_rate": rate, "chat_unique": unique, "emote_burst": emote}
