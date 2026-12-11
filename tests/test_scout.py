from datetime import datetime, timedelta, timezone
from pathlib import Path

from clipper.scout import parse, score

FIX = Path(__file__).parent / "fixtures"
F = {"min_rate_per_1k": 1.0, "min_remaining_usd": 500, "required_platform": "tiktok",
     "content_type": "clipping", "niches": ["gaming", "streamer", "stream", "twitch", "kick"]}
S = {"budget_saturation_usd": 1000, "days_left_saturation": 7, "competition_per_usd": 100,
     "supply_full_vods": 10}


def _by_title(cs):
    return {c["title"]: c for c in cs}


def test_parse_discover_dom():
    cs, strategy = parse.parse_discover((FIX / "discover_sample.html").read_text())
    assert strategy == "dom"
    t = _by_title(cs)
    kai = t["Kai Cenat GTA 6 Clipping"]
    assert kai["rate_low"] == 1.5 and kai["spent_usd"] == 2753 and kai["budget_usd"] == 5000
    assert kai["trailing_n"] == 410 and kai["age"] == "3d" and kai["content_type"] == "clipping"
    adin = t["Adin Ross Kick Stream Clipping"]
    assert adin["budget_usd"] == 10_000 and adin["rate_low"] == 1.25
    fn = t["Fortnite Streamer Clipping"]
    assert (fn["rate_low"], fn["rate_high"]) == (0.2, 1.5) and fn["trailing_n"] == 5800
    pool = t["Music Launch Group"]
    assert pool["pool_usd"] == 9000 and "rate_low" not in pool and pool.get("is_group")
    assert t["Skincare UGC Videos"]["content_type"] == "ugc"


def test_prefilter():
    cs, _ = parse.parse_discover((FIX / "discover_sample.html").read_text())
    t = _by_title(cs)
    assert score.prefilter(t["Kai Cenat GTA 6 Clipping"], F) == []
    assert score.prefilter(t["Adin Ross Kick Stream Clipping"], F) == []
    assert any("not above" in r for r in score.prefilter(t["Podcast Highlights Clipping"], F))   # $1.00 exactly
    assert any("not above" in r for r in score.prefilter(t["Fortnite Streamer Clipping"], F))    # low end $0.20
    assert any("pool" in r for r in score.prefilter(t["Music Launch Group"], F))
    assert any("content type" in r for r in score.prefilter(t["Skincare UGC Videos"], F))


def test_campaign_page_and_postfilter():
    d = parse.parse_campaign_page((FIX / "campaign_sample.html").read_text())
    assert set(d["platforms"]) == {"tiktok", "instagram", "youtube"}
    assert d["twitch_logins"] == ["kaicenat"]
    assert d["max_payout_usd"] == 500 and d["min_views"] == 2000
    c = {"title": "Kai Cenat GTA 6 Clipping", **d}
    assert score.postfilter(c, F) == []
    assert score.postfilter({**c, "platforms": ["youtube"]}, F)


def test_score_uses_history_and_competition():
    c = {"id": "x", "rate_low": 1.5, "spent_usd": 2753, "budget_usd": 5000, "trailing_n": 410}
    now = datetime.now(timezone.utc)
    hist = [{"ts": (now - timedelta(days=2)).isoformat(), "spent_usd": 1753},
            {"ts": now.isoformat(), "spent_usd": 2753}]
    s = score.score(c, hist, S, supply_vods=12)
    assert round(s.burn_per_day) == 500 and round(s.days_left, 1) == 4.5
    assert round(s.competition, 1) == round(410 / (2247 / 100), 1)
    assert 0 < s.opportunity < 1.5
    # less competition -> higher opportunity
    s2 = score.score({**c, "trailing_n": 20}, hist, S, supply_vods=12)
    assert s2.opportunity > s.opportunity


def test_score_fallbacks_are_noted():
    s = score.score({"id": "y", "rate_low": 1.2}, [], S, supply_vods=None)
    assert len(s.notes) == 4 and s.opportunity > 0
