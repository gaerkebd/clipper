"""Deep-parse a campaign page for streamer/game requirements, restrictions, and channel links.

Goes further than scout.parse.parse_campaign_page by:
  - Extracting clip duration / view requirements as structured fields
  - Pulling all Twitch/YouTube/Kick channel links (from both page text and <a href> tags)
  - Identifying content restrictions (what streamers/games are allowed/excluded)
  - Returning external links worth following for more channel mentions
"""
from __future__ import annotations

import re
from typing import Any

from bs4 import BeautifulSoup

# Channel URL patterns — anchored to avoid matching /videos, /clips, /settings, etc.
TWITCH_CH_RE = re.compile(
    r'twitch\.tv/([A-Za-z0-9_]{3,25})(?:[/"\'?#\s]|$)',
    re.I,
)
YOUTUBE_CH_RE = re.compile(
    r'youtube\.com/(?:@|c/|channel/|user/)([A-Za-z0-9_\-\.]{2,50})(?:[/"\'?#\s]|$)',
    re.I,
)
KICK_CH_RE = re.compile(
    r'kick\.com/([A-Za-z0-9_\-]{2,40})(?:[/"\'?#\s]|$)',
    re.I,
)

# Clip duration requirements
DURATION_RANGE_RE = re.compile(
    r'(?:between\s+(\d+)\s+and\s+(\d+)\s*seconds?'
    r'|(\d+)\s*[-–]\s*(\d+)\s*seconds?)',
    re.I,
)
DURATION_MIN_RE = re.compile(r'(?:min(?:imum)?|at least)\s+(\d+)\s*seconds?', re.I)
DURATION_MAX_RE = re.compile(r'(?:max(?:imum)?|up to|no more than|under)\s+(\d+)\s*seconds?', re.I)

# Minimum views
VIEWS_RE = re.compile(
    r'(?:min(?:imum)?|at least|require[sd]?)\s+([\d,]+)\s*([KkMm])?\s*views?',
    re.I,
)

# Domains to skip when collecting external links (auth pages, CDN assets, etc.)
_SKIP_DOMAINS = re.compile(
    r'(contentrewards\.com|google\.com/|facebook\.com/login|twitter\.com/intent'
    r'|discord\.gg|t\.me/|\.png|\.jpg|\.svg|\.ico|\.gif|\.webp)',
    re.I,
)
# Only follow content-hosting domains
_FOLLOW_DOMAINS = re.compile(r'(twitch\.tv|youtube\.com|youtu\.be|kick\.com)', re.I)

# Twitch login values that are not streamers
_TWITCH_SYSTEM_PATHS = {
    "login", "oauth", "settings", "directory", "videos", "clips", "dashboard",
    "subscriptions", "wallet", "drops", "prime", "turbo", "bits", "safety",
    "moderator", "inventory", "following", "browse", "search",
}


def _money(num: str, suffix: str | None) -> float:
    v = float(num.replace(",", ""))
    if suffix:
        v *= {"k": 1e3, "m": 1e6}[suffix.lower()]
    return v


TWITCH_VOD_URL_RE = re.compile(r'twitch\.tv/videos/(\d{6,12})(?:[/"\'?#\s]|$)', re.I)
YOUTUBE_VIDEO_RE = re.compile(
    r'(?:youtube\.com/watch\?(?:[^"\'&\s]*&)?v=|youtu\.be/)([A-Za-z0-9_\-]{11})(?:[&"\'?#\s]|$)',
    re.I,
)
DRIVE_RE = re.compile(r'https?://drive\.google\.com/\S+', re.I)
TWITCH_VOD_ID_RE = re.compile(r'^\d{6,12}$')


def parse_manual_input(lines: list[str]) -> dict[str, Any]:
    """
    Parse user-pasted lines into actionable sources.

    Handles:
      • Twitch channel URLs              twitch.tv/<login>
      • Twitch VOD URLs                  twitch.tv/videos/<id>
      • Bare Twitch VOD IDs              e.g. 2320123456
      • YouTube channel URLs             youtube.com/@handle or /c/handle
      • YouTube video URLs               youtube.com/watch?v=... or youtu.be/...
      • Kick channel URLs                kick.com/<channel>
      • Google Drive links               drive.google.com/...  (noted, not fetched)
      • Local file paths                 read as text and scanned recursively
    """
    channels: dict[str, list[str]] = {"twitch": [], "youtube": [], "kick": []}
    direct_vods: list[dict[str, Any]] = []   # Twitch VODs we can ingest directly
    direct_urls: list[dict[str, Any]] = []   # YouTube/Kick video URLs for ingest url
    drive_links: list[str] = []
    unrecognised: list[str] = []

    def _process(line: str) -> None:
        line = line.strip()
        if not line or line.startswith("#"):
            return

        # Google Drive link
        if DRIVE_RE.match(line):
            drive_links.append(line)
            return

        # Local file path
        from pathlib import Path as _Path
        p = _Path(line).expanduser()
        if p.exists() and p.is_file():
            try:
                text = p.read_text(encoding="utf-8", errors="ignore")
                for sub in text.splitlines():
                    _process(sub)
            except Exception:  # noqa: BLE001
                pass
            return

        # Twitch VOD URL
        m = TWITCH_VOD_URL_RE.search(line)
        if m:
            vid = m.group(1)
            direct_vods.append({
                "platform": "twitch", "vod_id": vid,
                "url": f"https://www.twitch.tv/videos/{vid}",
                "ingest_cmd": f"clipper ingest twitch {vid}",
                "auto_cmd": f"clipper auto {vid}",
                "source": "manual",
            })
            # Also harvest the channel name if present in the URL
            ch_m = TWITCH_CH_RE.search(line)
            if ch_m and ch_m.group(1).lower() not in _TWITCH_SYSTEM_PATHS | {"videos"}:
                _add(channels["twitch"], ch_m.group(1).lower())
            return

        # Bare Twitch VOD ID
        if TWITCH_VOD_ID_RE.match(line):
            direct_vods.append({
                "platform": "twitch", "vod_id": line,
                "url": f"https://www.twitch.tv/videos/{line}",
                "ingest_cmd": f"clipper ingest twitch {line}",
                "auto_cmd": f"clipper auto {line}",
                "source": "manual",
            })
            return

        # YouTube video URL
        m = YOUTUBE_VIDEO_RE.search(line)
        if m:
            direct_urls.append({
                "platform": "youtube", "video_id": m.group(1),
                "url": f"https://www.youtube.com/watch?v={m.group(1)}",
                "ingest_cmd": f"clipper ingest url 'https://www.youtube.com/watch?v={m.group(1)}'",
                "auto_cmd": f"clipper auto 'https://www.youtube.com/watch?v={m.group(1)}'",
                "source": "manual",
            })
            return

        # YouTube channel URL
        m = YOUTUBE_CH_RE.search(line)
        if m:
            _add(channels["youtube"], m.group(1))
            return

        # Kick channel URL
        m = KICK_CH_RE.search(line)
        if m and m.group(1).lower() not in {"videos", "clips", "browse", "search"}:
            _add(channels["kick"], m.group(1).lower())
            return

        # Twitch channel URL (must come after VOD URL check)
        m = TWITCH_CH_RE.search(line)
        if m and m.group(1).lower() not in _TWITCH_SYSTEM_PATHS:
            _add(channels["twitch"], m.group(1).lower())
            return

        # Bare bare channel handle (no protocol/domain) → assume Twitch
        if re.match(r'^[A-Za-z0-9_]{3,25}$', line):
            _add(channels["twitch"], line.lower())
            return

        unrecognised.append(line)

    def _add(lst: list, val: str) -> None:
        if val not in lst:
            lst.append(val)

    for raw_line in lines:
        _process(raw_line)

    for key in channels:
        channels[key] = sorted(set(channels[key]))

    return {
        "channels": channels,
        "direct_vods": direct_vods,
        "direct_urls": direct_urls,
        "drive_links": drive_links,
        "unrecognised": unrecognised,
    }


def parse_campaign_brief(html: str, page_url: str = "") -> dict[str, Any]:
    """
    Returns:
      channels       — {twitch: [...], youtube: [...], kick: [...]}
      requirements   — clip_duration, min_views, game_context, restrictions
      external_links — content-host URLs worth following for more channel names
      raw_text       — first 8 000 chars of visible page text
    """
    soup = BeautifulSoup(html, "html.parser")

    # Harvest href links before stripping scripts/styles
    all_hrefs: list[str] = [
        a["href"] for a in soup.find_all("a", href=True)
        if a["href"].startswith("http")
    ]

    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()

    main = soup.find("main") or soup.body or soup
    text = re.sub(r"\s+", " ", " ".join(main.stripped_strings))
    combined = text + " " + " ".join(all_hrefs)

    # --- channels ---
    twitch = sorted({
        m.group(1).lower()
        for m in TWITCH_CH_RE.finditer(combined)
        if m.group(1).lower() not in _TWITCH_SYSTEM_PATHS
    })
    youtube = sorted({m.group(1) for m in YOUTUBE_CH_RE.finditer(combined)})
    kick = sorted({
        m.group(1).lower()
        for m in KICK_CH_RE.finditer(combined)
        if m.group(1).lower() not in {"videos", "clips", "browse", "search"}
    })

    # --- clip duration ---
    dur: dict[str, int | None] = {"min_s": None, "max_s": None}
    m = DURATION_RANGE_RE.search(text)
    if m:
        g = m.groups()
        if g[0] and g[1]:
            dur["min_s"], dur["max_s"] = int(g[0]), int(g[1])
        elif g[2] and g[3]:
            dur["min_s"], dur["max_s"] = int(g[2]), int(g[3])
    m = DURATION_MIN_RE.search(text)
    if m and dur["min_s"] is None:
        dur["min_s"] = int(m.group(1))
    m = DURATION_MAX_RE.search(text)
    if m and dur["max_s"] is None:
        dur["max_s"] = int(m.group(1))

    # --- min views ---
    min_views: float | None = None
    mv = VIEWS_RE.search(text)
    if mv:
        min_views = _money(mv.group(1), mv.group(2))

    # --- game context (sentences mentioning gameplay / game name) ---
    game_ctx = re.findall(
        r'(?:[Gg]ame|[Gg]ameplay|[Pp]laying|[Cc]lips? from)[^.!?]{0,100}',
        text,
    )[:5]

    # --- restriction / requirement sentences ---
    restrictions: list[str] = []
    for pat in (
        r'(?:[Mm]ust|[Rr]equired?|[Oo]nly|[Rr]estriction|[Rr]equirement|[Ee]ligible|[Aa]llowed)[^.!?]{0,200}',
        r'(?:[Cc]annot|[Mm]ust not|[Nn]ot allowed|[Pp]rohibited|[Bb]anned)[^.!?]{0,200}',
    ):
        restrictions.extend(re.findall(pat, text))
    restrictions = restrictions[:10]

    # --- external links worth following ---
    ext_links = sorted({
        href for href in all_hrefs
        if _FOLLOW_DOMAINS.search(href) and not _SKIP_DOMAINS.search(href)
    })[:20]

    return {
        "channels": {"twitch": twitch, "youtube": youtube, "kick": kick},
        "requirements": {
            "clip_duration": dur,
            "min_views": min_views,
            "game_context": game_ctx,
            "restrictions": restrictions,
        },
        "external_links": ext_links,
        "raw_text": text[:8000],
    }
