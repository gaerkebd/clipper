"""Scout pipeline: fetch Discover -> parse -> snapshot -> prefilter -> fetch briefs -> postfilter -> score -> recommend."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .. import db
from ..config import Config
from ..twitch import Helix
from . import parse, score
from .fetch import PoliteFetcher
from .recommend import recommend


def run_scout(cfg: Config, html_file: Path | None = None, offline: bool = False,
              use_llm: bool = True, log=print) -> dict[str, Any]:
    sc = cfg["scout"]
    ts = db.utcnow()
    stamp = ts.replace(":", "").replace("-", "")
    raw_dir = cfg.data_dir / "raw"
    conn = db.connect(cfg.data_dir)
    fetcher = None if offline else PoliteFetcher(sc["user_agent"], sc["request_delay_s"], raw_dir)

    # 1. Discover listing
    if html_file:
        html = Path(html_file).read_text(encoding="utf-8")
        log(f"[scout] parsing local file {html_file}")
    else:
        log(f"[scout] fetching {sc['discover_url']}")
        html = fetcher.get(sc["discover_url"], save_as=f"discover_{stamp}.html")
    campaigns, strategy = parse.parse_discover(html, base_url=sc["discover_url"].rsplit("/", 1)[0])
    log(f"[scout] parsed {len(campaigns)} campaigns via {strategy}")
    if not campaigns:
        log("[scout] nothing parsed. Run `clipper scout dump` and send the saved HTML so the parser can be tuned.")
        return {"ts": ts, "campaigns": 0, "strategy": strategy}

    for c in campaigns:
        db.upsert_campaign(conn, c, ts)
        db.add_snapshot(conn, c, ts)
    conn.commit()

    # 2. Cheap filters on listing data
    f = sc["filters"]
    pre_pass = []
    rejected: list[score.Scored] = []
    for c in campaigns:
        reasons = score.prefilter(c, f)
        if reasons:
            s = score.Scored(campaign=c, rate=c.get("rate_low"), passed=False, reasons=reasons)
            rejected.append(s)
        else:
            pre_pass.append(c)
    log(f"[scout] {len(pre_pass)} pass listing filters (rate > ${f['min_rate_per_1k']}/1K, "
        f">= ${f['min_remaining_usd']} left, {f['content_type']})")

    # rank by a brief-less score so we only fetch the most promising briefs
    def hist(cid: str) -> list[dict]:
        return [dict(r) for r in db.history(conn, cid)]

    prelim = sorted(pre_pass, key=lambda c: score.score(c, hist(c["id"]), sc["score"], None).opportunity,
                    reverse=True)[: sc["max_campaign_pages"]]

    # 3. Campaign briefs (platforms, niche, Twitch logins, limits)
    briefs: dict[str, str] = {}
    for c in prelim:
        if offline:
            continue
        try:
            page = fetcher.get(c["url"], save_as=f"campaign_{c['id']}_{stamp}.html")
        except Exception as e:  # noqa: BLE001 — one bad page shouldn't kill the run
            log(f"[scout] brief fetch failed for {c['id']}: {e}")
            continue
        details = parse.parse_campaign_page(page)
        briefs[c["id"]] = details.get("brief", "")
        for k, v in details.items():
            if v is not None and (k != "content_type" or not c.get("content_type")):
                c[k] = v
        db.upsert_campaign(conn, c, ts)
    conn.commit()

    # 4. Twitch supply (VODs in lookback) for briefs that name a Twitch channel
    helix = None
    cid_, csec = Config.secret("TWITCH_CLIENT_ID"), Config.secret("TWITCH_CLIENT_SECRET")
    if cid_ and csec and not offline:
        helix = Helix(cid_, csec)
    supply_cache: dict[str, int | None] = {}

    def supply(c: dict) -> int | None:
        logins = c.get("twitch_logins") or []
        if not helix or not logins:
            return None
        login = logins[0]
        if login not in supply_cache:
            try:
                u = helix.user(login)
                supply_cache[login] = len(helix.archives(u["id"], sc["score"]["supply_lookback_days"])) if u else None
            except Exception as e:  # noqa: BLE001
                log(f"[scout] twitch lookup failed for {login}: {e}")
                supply_cache[login] = None
        return supply_cache[login]

    # 5. Post-filters + final score
    final: list[score.Scored] = []
    for c in prelim:
        reasons = score.postfilter(c, f)
        s = score.score(c, hist(c["id"]), sc["score"], supply(c))
        if reasons:
            s.passed, s.reasons = False, reasons
        final.append(s)
    final.sort(key=lambda s: (s.passed, s.opportunity), reverse=True)
    passed = [s for s in final if s.passed]
    log(f"[scout] {len(passed)} campaigns pass all filters")

    groups = score.group_by_source(passed)
    report: dict[str, Any] = {
        "ts": ts, "strategy": strategy, "campaigns": len(campaigns), "passed": len(passed),
        "ranked": [s.to_dict() for s in final],
        "groups": groups,
        "rejected_sample": [s.to_dict() for s in rejected[:20]],
    }

    # 6. LLM recommendation over the top N
    key = Config.secret("ANTHROPIC_API_KEY")
    if use_llm and key and passed:
        top = [s.to_dict() for s in passed[: sc["recommender"]["top_n_briefs"]]]
        log(f"[scout] asking {sc['recommender']['model']} to pick from top {len(top)}")
        report["recommendation"] = recommend(top, briefs, sc["recommender"]["model"], key)
    elif use_llm and not key:
        report["recommendation"] = {"skipped": "ANTHROPIC_API_KEY not set"}

    conn.execute("INSERT OR REPLACE INTO scout_runs VALUES (?, ?, ?, ?)",
                 (ts, len(campaigns), len(passed), json.dumps(report.get("recommendation"))))
    conn.commit()
    out = cfg.data_dir / f"scout_report_{stamp}.json"
    out.write_text(score.dumps(report), encoding="utf-8")
    (cfg.data_dir / "scout_report_latest.json").write_text(score.dumps(report), encoding="utf-8")
    report["report_path"] = str(out)
    if fetcher:
        fetcher.close()
    return report
