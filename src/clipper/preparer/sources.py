"""Discover recent VODs from channels found in a campaign brief.

Twitch: uses Helix API to get real VOD IDs -> ready for `clipper ingest twitch <id>`.
YouTube: returns channel streams page URL -> ready for `clipper ingest url <url>` or
         `clipper auto <url>` (yt-dlp picks the most recent stream).
Kick:   returns the channel VODs page (Kick has no public API).
"""
from __future__ import annotations

from typing import Any

from ..twitch import Helix, parse_duration


def twitch_vods(
    helix: Helix,
    logins: list[str],
    lookback_days: int,
    min_hours: float,
    max_per_channel: int = 3,
    log=print,
) -> list[dict[str, Any]]:
    """Return recent Twitch VODs sorted newest-first, filtered by minimum duration."""
    sources: list[dict[str, Any]] = []
    for login in logins:
        try:
            user = helix.user(login)
            if not user:
                log(f"[preparer] twitch user not found: {login}")
                continue
            vods = helix.archives(user["id"], lookback_days)
            kept = 0
            for v in vods:
                dur_s = parse_duration(v.get("duration", "0s"))
                if dur_s < min_hours * 3600:
                    continue
                sources.append({
                    "platform": "twitch",
                    "channel": login,
                    "vod_id": v["id"],
                    "title": v.get("title", ""),
                    "published_at": v.get("published_at", ""),
                    "duration_h": round(dur_s / 3600, 2),
                    "url": v.get("url") or f"https://www.twitch.tv/videos/{v['id']}",
                    "ingest_cmd": f"clipper ingest twitch {v['id']}",
                    "auto_cmd": f"clipper auto {v['id']}",
                })
                kept += 1
                if kept >= max_per_channel:
                    break
            log(f"[preparer] twitch/{login}: {kept} VOD(s) in lookback")
        except Exception as e:  # noqa: BLE001
            log(f"[preparer] twitch vod lookup failed for {login}: {e}")

    # Newest first; break ties by duration (longer = more clip opportunities)
    sources.sort(key=lambda s: (s["published_at"], s["duration_h"]), reverse=True)
    return sources


def youtube_sources(handles: list[str]) -> list[dict[str, Any]]:
    """Return YouTube stream-list URLs.  yt-dlp will pick the latest VOD from that URL."""
    out = []
    for handle in handles:
        url = f"https://www.youtube.com/@{handle}/streams"
        out.append({
            "platform": "youtube",
            "channel": handle,
            "url": url,
            "ingest_cmd": f"clipper ingest url '{url}'",
            "auto_cmd": f"clipper auto '{url}'",
            "note": "yt-dlp fetches the latest stream from this page; paste a specific video URL for a targeted VOD",
        })
    return out


def kick_sources(channels: list[str]) -> list[dict[str, Any]]:
    """Kick has no public VOD API — return the VOD browse page so the user can copy a URL."""
    out = []
    for ch in channels:
        url = f"https://kick.com/{ch}/videos"
        out.append({
            "platform": "kick",
            "channel": ch,
            "url": url,
            "ingest_cmd": None,
            "auto_cmd": None,
            "note": f"Browse {url}, copy a VOD URL, then run: clipper auto <url>",
        })
    return out
