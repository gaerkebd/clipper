"""Parse Content Rewards pages.

The Discover page is a Next.js app. The exact markup is not documented, so parsing runs
three strategies in order and keeps the first that yields campaigns:

  1. __NEXT_DATA__ JSON (pages router)               -> structured, most reliable
  2. RSC flight chunks (self.__next_f.push) as JSON   -> structured, app router
  3. DOM text around every /c/campaigns/{uuid} link   -> regex over the card's visible text

Known listing fields (confirmed by hand):
  "$2,753 / $5,000"  -> spent / total budget
  "$1/1K" or "$0.20–$1.50/1K" -> rate per 1,000 views
  "$9K pool"         -> pool campaign (no per-1K rate)
  trailing number    -> unlabeled count (submissions or participants: still unconfirmed)
"""
from __future__ import annotations

import json
import re
from typing import Any, Iterable

from bs4 import BeautifulSoup

UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
CAMPAIGN_HREF_RE = re.compile(r"/c/campaigns/(" + UUID_RE.pattern + r")", re.I)

MONEY = r"\$\s?([\d][\d,]*(?:\.\d+)?)\s?([KkMm])?"
RATE_RANGE_RE = re.compile(MONEY + r"\s*(?:–|—|-|to)\s*" + MONEY + r"\s*/\s*1\s?[Kk]\b")
RATE_RE = re.compile(MONEY + r"\s*/\s*1\s?[Kk]\b")
SPENT_BUDGET_RE = re.compile(MONEY + r"\s*/\s*" + MONEY + r"(?!\s*/?\s*1\s?[Kk]\b)")
POOL_RE = re.compile(MONEY + r"\s*pool\b", re.I)
AGE_RE = re.compile(r"^(?:today|now|\d+\s?(?:m|h|d|w|mo|y))$", re.I)
COUNT_RE = re.compile(r"^([\d][\d,]*(?:\.\d+)?)\s?([KkMm])?$")

PLATFORM_WORDS = {
    "tiktok": [r"\btik\s?tok\b"],
    "instagram": [r"\binstagram\b", r"\breels?\b"],
    "youtube": [r"\byoutube\b", r"\bshorts\b"],
    "x": [r"\btwitter\b", r"\bx\.com\b", r"\bon x\b"],
}
# keyword -> canonical niche. First match wins, so game/streamer words are checked first.
NICHE_MAP = [
    ("gaming", ["gaming", "gamer", "game", "esports", "gta", "fortnite", "minecraft", "valorant", "cod",
                "call of duty", "warzone", "roblox", "apex", "league of legends", "cs2", "rust", "speedrun"]),
    ("streamer", ["streamer", "stream", "streams", "twitch", "kick", "irl", "vod", "livestream"]),
    ("podcast", ["podcast", "pod"]),
    ("music", ["music", "song", "artist", "album"]),
    ("entertainment", ["entertainment", "movie", "tv", "show"]),
    ("technology", ["technology", "tech", "ai", "app", "saas"]),
    ("finance", ["finance", "trading", "crypto", "invest"]),
    ("fitness", ["fitness", "gym", "health", "wellness", "skincare", "beauty"]),
]


def classify_niche(text: str) -> str | None:
    low = text.lower()
    for niche, words in NICHE_MAP:
        if any(re.search(rf"\b{re.escape(w)}\b", low) for w in words):
            return niche
    return None


def money(num: str | None, suffix: str | None) -> float | None:
    if num is None:
        return None
    v = float(num.replace(",", ""))
    if suffix:
        v *= {"k": 1e3, "m": 1e6}[suffix.lower()]
    return v


def count(s: str) -> float | None:
    m = COUNT_RE.match(s.strip())
    return money(m.group(1), m.group(2)) if m else None


# ---------------------------------------------------------------- text-level field extraction

def fields_from_text(strings: list[str]) -> dict[str, Any]:
    """Extract rate / spent / budget / pool / trailing count / age / title from a card's visible strings."""
    text = " | ".join(strings)
    out: dict[str, Any] = {}

    m = RATE_RANGE_RE.search(text)
    if m:
        out["rate_low"], out["rate_high"] = money(m.group(1), m.group(2)), money(m.group(3), m.group(4))
    else:
        m = RATE_RE.search(text)
        if m:
            out["rate_low"] = out["rate_high"] = money(m.group(1), m.group(2))

    for m in SPENT_BUDGET_RE.finditer(text):
        spent, budget = money(m.group(1), m.group(2)), money(m.group(3), m.group(4))
        if budget and spent is not None and spent <= budget * 1.05:
            out["spent_usd"], out["budget_usd"] = spent, budget
            break

    m = POOL_RE.search(text)
    if m:
        out["pool_usd"] = money(m.group(1), m.group(2))

    # trailing unlabeled count: last standalone number that isn't money
    for s in reversed(strings):
        s = s.strip()
        if s.startswith("$") or "/" in s:
            continue
        c = count(s)
        if c is not None:
            out["trailing_n"] = c
            break

    for s in strings:
        if AGE_RE.match(s.strip()):
            out["age"] = s.strip()
            break

    # title = first string that is not money, age, a count, or a badge
    for s in strings:
        t = s.strip()
        if (len(t) >= 4 and not t.startswith("$") and not AGE_RE.match(t) and count(t) is None
                and t.lower() not in {"verified", "clipping", "ugc", "all", "new"}):
            out["title"] = t
            break
    if len(strings) > 1:
        out["org_guess"] = next((s.strip() for s in strings[1:] if len(s.strip()) >= 2
                                 and not s.strip().startswith("$") and count(s) is None
                                 and not AGE_RE.match(s.strip())), None)
    return out


# ---------------------------------------------------------------- strategy 1 + 2: embedded JSON

RATE_KEYS = re.compile(r"(cpm|rate|per_?1k|per_?thousand|reward_?per|payout_?per)", re.I)
BUDGET_KEYS = re.compile(r"(total_?budget|budget)$", re.I)
SPENT_KEYS = re.compile(r"(spent|paid|used|budget_?used|amount_?paid|total_?paid)", re.I)


def _walk(obj: Any) -> Iterable[dict]:
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def _num(v: Any) -> float | None:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    if isinstance(v, str):
        m = re.search(MONEY, v) or re.match(r"^([\d][\d,]*(?:\.\d+)?)([KkMm])?$", v.strip())
        if m:
            return money(m.group(1), m.group(2))
    return None


def campaigns_from_json(blob: Any) -> list[dict]:
    """Find campaign-shaped dicts anywhere in a JSON tree."""
    found: dict[str, dict] = {}
    for d in _walk(blob):
        cid = d.get("id") or d.get("uuid") or d.get("campaignId")
        if not (isinstance(cid, str) and UUID_RE.fullmatch(cid)):
            continue
        keys = list(d.keys())
        if not any(RATE_KEYS.search(k) or BUDGET_KEYS.search(k) for k in keys):
            continue
        c: dict[str, Any] = {"id": cid.lower(), "source": "json"}
        c["title"] = d.get("title") or d.get("name")
        org = d.get("organization") or d.get("org") or d.get("brand") or d.get("company")
        c["org"] = org.get("name") if isinstance(org, dict) else org
        for k in keys:
            v = d[k]
            if RATE_KEYS.search(k) and _num(v) is not None and "rate_low" not in c:
                r = _num(v)
                # cents-per-view or per-view encodings: normalise to $/1k
                if r is not None and r < 0.05:
                    r *= 1000
                c["rate_low"] = c["rate_high"] = r
            elif BUDGET_KEYS.search(k) and _num(v) is not None:
                c["budget_usd"] = _num(v)
            elif SPENT_KEYS.search(k) and _num(v) is not None:
                c["spent_usd"] = _num(v)
        for k in ("category", "niche", "vertical"):
            if isinstance(d.get(k), str):
                c["niche"] = d[k].lower()
        for k in ("type", "campaignType", "contentType"):
            if isinstance(d.get(k), str):
                c["content_type"] = d[k].lower()
        for k in ("submissions", "submissionCount", "participants", "creatorCount", "clips"):
            if isinstance(d.get(k), (int, float)):
                c["trailing_n"] = float(d[k])
        found[c["id"]] = {**found.get(c["id"], {}), **{k: v for k, v in c.items() if v is not None}}
    return list(found.values())


def _next_data(soup: BeautifulSoup) -> Any | None:
    tag = soup.find("script", id="__NEXT_DATA__")
    if tag and tag.string:
        try:
            return json.loads(tag.string)
        except json.JSONDecodeError:
            return None
    return None


FLIGHT_RE = re.compile(r"self\.__next_f\.push\(\[\d+,\s*(\".*?\")\]\)", re.S)


def _flight_json(html: str) -> list[Any]:
    """Decode RSC flight chunks and pull out every parseable JSON array/object."""
    blobs: list[Any] = []
    chunks = []
    for m in FLIGHT_RE.finditer(html):
        try:
            chunks.append(json.loads(m.group(1)))
        except json.JSONDecodeError:
            continue
    stream = "".join(chunks)
    for line in stream.splitlines():
        _, _, payload = line.partition(":")
        payload = payload.strip()
        if payload[:1] in "[{":
            try:
                blobs.append(json.loads(payload))
            except json.JSONDecodeError:
                continue
    return blobs


# ---------------------------------------------------------------- strategy 3: DOM

def _card_strings(a) -> list[str]:
    """Visible strings of the card around a campaign link. Climb until the card has a money figure."""
    node = a
    for _ in range(5):
        strings = [s for s in node.stripped_strings]
        if any("$" in s for s in strings) and len(strings) >= 2:
            return strings
        if node.parent is None:
            break
        node = node.parent
    return [s for s in a.stripped_strings]


def campaigns_from_dom(soup: BeautifulSoup, base_url: str) -> list[dict]:
    out: dict[str, dict] = {}
    for a in soup.find_all("a", href=CAMPAIGN_HREF_RE):
        cid = CAMPAIGN_HREF_RE.search(a["href"]).group(1).lower()
        strings = _card_strings(a)
        f = fields_from_text(strings)
        if not f:
            continue
        f.update({"id": cid, "url": base_url.rstrip("/") + f"/c/campaigns/{cid}", "source": "dom",
                  "card_text": " | ".join(strings)[:500]})
        if "group=1" in a["href"]:
            f["is_group"] = True
        out[cid] = {**out.get(cid, {}), **f}
    return list(out.values())


# ---------------------------------------------------------------- entry points

def parse_discover(html: str, base_url: str = "https://contentrewards.com") -> tuple[list[dict], str]:
    soup = BeautifulSoup(html, "html.parser")
    nd = _next_data(soup)
    if nd is not None:
        cs = campaigns_from_json(nd)
        if cs:
            return _finish(cs, base_url), "next_data"
    for blob in _flight_json(html):
        cs = campaigns_from_json(blob)
        if cs:
            return _finish(cs, base_url), "rsc_flight"
    return _finish(campaigns_from_dom(soup, base_url), base_url), "dom"


# These are payment-model labels, not content types.  The JSON often stores
# the billing model (cpm = cost-per-mille) in the same field that campaign
# type would live in; we should not treat them as content-type labels.
_PAYMENT_MODELS = {"cpm", "cpc", "flat", "fixed", "pool", "hybrid"}


def _finish(cs: list[dict], base_url: str) -> list[dict]:
    for c in cs:
        c.setdefault("url", base_url.rstrip("/") + f"/c/campaigns/{c['id']}")
        hay = " ".join(str(c.get(k) or "") for k in ("title", "org", "org_guess", "card_text")).lower()
        # Reclassify when the JSON gave us a payment-model label instead of a content type.
        if not c.get("content_type") or c.get("content_type") in _PAYMENT_MODELS:
            c["content_type"] = "ugc" if re.search(r"\bugc\b", hay) else ("clipping" if "clip" in hay else None)
        if not c.get("niche"):
            c["niche"] = classify_niche(hay)
    return cs


def parse_campaign_page(html: str) -> dict[str, Any]:
    """Brief text + platforms + per-clip limits from a single campaign page."""
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style", "noscript", "svg"]):
        t.decompose()
    main = soup.find("main") or soup.body or soup
    text = re.sub(r"\s+", " ", " ".join(main.stripped_strings))
    low = text.lower()
    platforms = [p for p, pats in PLATFORM_WORDS.items() if any(re.search(x, low) for x in pats)]
    out: dict[str, Any] = {"brief": text[:8000], "platforms": platforms or None}

    m = re.search(r"(?:max(?:imum)?|cap)[^$]{0,30}" + MONEY, text, re.I)
    if m:
        out["max_payout_usd"] = money(m.group(1), m.group(2))
    m = re.search(r"(?:min(?:imum)?)[^$\d]{0,30}" + MONEY, text, re.I)
    if m:
        out["min_payout_usd"] = money(m.group(1), m.group(2))
    m = re.search(r"min(?:imum)?[^\d]{0,30}([\d][\d,]*(?:\.\d+)?)\s?([KkMm])?\s*views", text, re.I)
    if m:
        out["min_views"] = money(m.group(1), m.group(2))

    out["source_links"] = sorted(set(re.findall(
        r"(?:twitch\.tv|kick\.com|youtube\.com/@)[/]?([A-Za-z0-9_\-]{2,40})", text)))
    out["twitch_logins"] = sorted(set(l.lower() for l in re.findall(r"twitch\.tv/([A-Za-z0-9_]{3,25})", text)))
    out["niche"] = classify_niche(text)
    if re.search(r"\bugc\b|user[- ]generated", low):
        out["content_type"] = "ugc"
    elif "clip" in low:
        out["content_type"] = "clipping"
    return out
