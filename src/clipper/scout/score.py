"""Filters and the opportunity score.

opportunity = rate
            x budget_factor  (remaining budget, saturating at budget_saturation_usd)
            x runway_factor  (days of budget left at the observed burn rate, saturating at N days)
            x supply_factor  (how much fresh footage the streamer produces)
            / (1 + competition)   (unlabeled trailing count per $100 of remaining budget)

Runway and competition need history or the trailing count; when missing they fall back to
neutral values and the reason is recorded in `notes` so the recommender can see it.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass
class Scored:
    campaign: dict[str, Any]
    rate: float | None = None
    remaining: float | None = None
    burn_per_day: float | None = None
    days_left: float | None = None
    competition: float | None = None
    supply_vods: int | None = None
    opportunity: float = 0.0
    passed: bool = True
    reasons: list[str] = field(default_factory=list)   # why it failed a filter
    notes: list[str] = field(default_factory=list)     # caveats on the score

    def to_dict(self) -> dict[str, Any]:
        c = self.campaign
        return {
            "id": c["id"], "title": c.get("title"), "org": c.get("org") or c.get("org_guess"),
            "url": c.get("url"), "niche": c.get("niche"), "content_type": c.get("content_type"),
            "platforms": c.get("platforms"), "rate_per_1k": self.rate,
            "spent_usd": c.get("spent_usd"), "budget_usd": c.get("budget_usd"),
            "remaining_usd": self.remaining, "burn_usd_per_day": self.burn_per_day,
            "days_left": self.days_left, "trailing_n": c.get("trailing_n"),
            "competition_per_100usd": self.competition, "supply_vods": self.supply_vods,
            "opportunity": round(self.opportunity, 4), "passed": self.passed,
            "fail_reasons": self.reasons, "notes": self.notes,
        }


def burn_rate(hist: list[dict]) -> float | None:
    """USD/day from the first and last snapshot that both have spend, at least 6 h apart."""
    pts = [(datetime.fromisoformat(h["ts"]), h["spent_usd"]) for h in hist if h.get("spent_usd") is not None]
    if len(pts) < 2:
        return None
    (t0, s0), (t1, s1) = pts[0], pts[-1]
    days = (t1 - t0).total_seconds() / 86400
    if days < 0.25:
        return None
    return max(0.0, (s1 - s0) / days)


def _matches_niche(c: dict, niches: list[str]) -> bool:
    hay = " ".join(str(c.get(k) or "") for k in ("niche", "title", "org", "org_guess", "card_text", "brief")).lower()
    return any(re.search(rf"\b{re.escape(n.lower())}\b", hay) for n in niches)


def prefilter(c: dict, f: dict) -> list[str]:
    """Filters that need only the listing row (cheap, run before fetching briefs)."""
    reasons = []
    rate = c.get("rate_low")
    if rate is None:
        reasons.append("no per-1K rate (pool or unparsed)")
    elif not rate > f["min_rate_per_1k"]:
        reasons.append(f"rate ${rate:.2f}/1K not above ${f['min_rate_per_1k']:.2f}")
    if c.get("budget_usd") is not None and c.get("spent_usd") is not None:
        rem = c["budget_usd"] - c["spent_usd"]
        if rem < f["min_remaining_usd"]:
            reasons.append(f"only ${rem:,.0f} budget left")
    ct = f.get("content_type", "any")
    if ct != "any" and c.get("content_type") and c["content_type"] != ct:
        reasons.append(f"content type {c['content_type']}")
    return reasons


def postfilter(c: dict, f: dict) -> list[str]:
    """Filters that need the brief."""
    reasons = []
    plat = f.get("required_platform")
    if plat and c.get("platforms") and plat not in c["platforms"]:
        reasons.append(f"{plat} not an allowed platform ({', '.join(c['platforms'])})")
    if f.get("niches") and not _matches_niche(c, f["niches"]):
        reasons.append("not a gaming/streamer niche")
    return reasons


def score(c: dict, hist: list[dict], s: dict, supply_vods: int | None) -> Scored:
    out = Scored(campaign=c)
    out.rate = c.get("rate_low")
    if c.get("budget_usd") is not None and c.get("spent_usd") is not None:
        out.remaining = max(0.0, c["budget_usd"] - c["spent_usd"])
    out.burn_per_day = burn_rate(hist)
    if out.remaining is not None and out.burn_per_day:
        out.days_left = out.remaining / out.burn_per_day

    if out.remaining is None:
        budget_f = 0.5
        out.notes.append("budget unknown: budget factor 0.5")
    else:
        budget_f = min(1.0, out.remaining / s["budget_saturation_usd"])

    if out.days_left is None:
        runway_f = 0.75
        out.notes.append("no burn history yet (needs 2+ runs 6 h apart): runway factor 0.75")
    else:
        runway_f = min(1.0, out.days_left / s["days_left_saturation"])

    n = c.get("trailing_n")
    if n is not None and out.remaining:
        out.competition = n / max(out.remaining / s["competition_per_usd"], 1e-6)
        comp_div = 1.0 + out.competition
    else:
        comp_div = 2.0
        out.notes.append("competition unknown: divisor 2.0")

    out.supply_vods = supply_vods
    if supply_vods is None:
        supply_f = 0.6
        out.notes.append("no Twitch login found in brief: supply factor 0.6")
    else:
        supply_f = min(1.0, max(0.1, supply_vods / s["supply_full_vods"]))

    out.opportunity = (out.rate or 0.0) * budget_f * runway_f * supply_f / comp_div
    return out


def group_by_source(scored: list[Scored]) -> list[dict[str, Any]]:
    """Roll campaigns up by streamer (Twitch login) or org so you pick a niche, not just a campaign."""
    groups: dict[str, list[Scored]] = {}
    for sc in scored:
        if not sc.passed:
            continue
        c = sc.campaign
        key = (c.get("twitch_logins") or [None])[0] or (c.get("org") or c.get("org_guess") or c.get("title") or c["id"])
        groups.setdefault(str(key).lower(), []).append(sc)
    rows = []
    for key, items in groups.items():
        rates = sorted(i.rate for i in items if i.rate)
        rows.append({
            "source": key,
            "campaigns": len(items),
            "best_opportunity": round(max(i.opportunity for i in items), 4),
            "median_rate": rates[len(rates) // 2] if rates else None,
            "remaining_usd": sum(i.remaining or 0 for i in items),
            "campaign_ids": [i.campaign["id"] for i in items],
        })
    return sorted(rows, key=lambda r: r["best_opportunity"], reverse=True)


def dumps(x: Any) -> str:
    return json.dumps(x, indent=2, default=str)
