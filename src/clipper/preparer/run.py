"""Preparer pipeline: deep-read a campaign brief -> discover VOD sources -> write a brief JSON.

Flow
----
1. Locate the campaign URL (from latest scout report or by ID).
2. Fetch (or reuse cached) campaign page HTML.
3. Deep-parse requirements, restrictions, and channel links.
4. Optionally follow external content-host links for more channel mentions.
5. MANUAL GATE — prompt for extra links/files from the campaign portal (skipped when
   manual_inputs=[] for non-interactive use such as `clipper auto --campaign`).
6. Query Twitch Helix for real VOD IDs; build YouTube/Kick URLs.
7. Write data/prepare_<campaign_id>.json and return the brief dict.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..config import Config
from ..twitch import Helix
from ..scout.fetch import PoliteFetcher
from . import parse as pparse
from . import sources as psources


def _prompt_gate(ch: dict[str, list[str]], log=print) -> list[str]:
    """Interactive prompt for the manual gate.  Returns the raw lines the user typed."""
    total = sum(len(v) for v in ch.values())
    log("")
    log("[preparer] ── MANUAL GATE " + "─" * 52)
    if total:
        all_ch = [f"twitch/{c}" for c in ch["twitch"]] \
               + [f"youtube/{c}" for c in ch["youtube"]] \
               + [f"kick/{c}" for c in ch["kick"]]
        log(f"[preparer] Auto-discovery found: {', '.join(all_ch)}")
    else:
        log("[preparer] Auto-discovery found 0 channels (campaign page may be behind login).")
    log("[preparer] Paste any extra sources from the campaign portal, one per line.")
    log("[preparer] Accepted formats:")
    log("[preparer]   • Twitch/YouTube/Kick channel or video URL")
    log("[preparer]   • Bare Twitch VOD id              e.g.  2320123456")
    log("[preparer]   • Google Drive folder or file link")
    log("[preparer]   • Local file path  (TXT/PDF — scanned for URLs)")
    log("[preparer]   • Bare channel handle              e.g.  trollheim")
    log("[preparer] Press Enter on an empty line when done.")
    log("")
    lines: list[str] = []
    while True:
        try:
            line = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not line:
            break
        lines.append(line)
    return lines


def run_preparer(cfg: Config, campaign_id: str,
                 manual_inputs: list[str] | None = None,
                 log=print) -> dict[str, Any]:
    """
    manual_inputs=None   → interactive: show the prompt gate and wait for user input.
    manual_inputs=[]     → silent: skip the gate entirely (for non-interactive callers).
    manual_inputs=[...]  → pre-supplied: use these lines without prompting.
    """
    pr = cfg.get("preparer") or {}
    sc = cfg["scout"]
    raw_dir = cfg.data_dir / "raw"

    campaign_url = sc["campaign_url_template"].format(id=campaign_id)

    # --- 1. Pull any metadata already in the latest scout report ---
    campaign_meta: dict[str, Any] = {"id": campaign_id, "url": campaign_url}
    report_path = cfg.data_dir / "scout_report_latest.json"
    if report_path.exists():
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
            for entry in report.get("ranked", []):
                c = entry.get("campaign", entry)
                if str(c.get("id", "")).lower() == campaign_id.lower():
                    campaign_meta.update(c)
                    break
        except Exception:  # noqa: BLE001
            pass

    title = campaign_meta.get("title") or campaign_id
    log(f"[preparer] campaign: {title}")
    log(f"[preparer] url: {campaign_url}")

    # --- 2. Fetch campaign page (reuse newest cached copy if present) ---
    fetcher = PoliteFetcher(sc["user_agent"], sc["request_delay_s"], raw_dir)
    try:
        cached = sorted(raw_dir.glob(f"campaign_{campaign_id}_*.html"))
        if cached:
            html = cached[-1].read_text(encoding="utf-8")
            log(f"[preparer] using cached brief: {cached[-1].name}")
        else:
            log("[preparer] fetching campaign page…")
            html = fetcher.get(campaign_url, save_as=f"campaign_{campaign_id}_prepare.html")
    finally:
        fetcher.close()

    # --- 3. Deep-parse ---
    brief = pparse.parse_campaign_brief(html, campaign_url)
    ch = brief["channels"]
    log(f"[preparer] channels on campaign page — "
        f"twitch={ch['twitch']}  youtube={ch['youtube']}  kick={ch['kick']}")
    log(f"[preparer] external links to follow: {len(brief['external_links'])}")

    # --- 4. Follow external content-host links for more channel mentions ---
    if pr.get("follow_external_links", True) and brief["external_links"]:
        follow_fetcher = PoliteFetcher(sc["user_agent"], sc["request_delay_s"], raw_dir)
        try:
            max_follow = int(pr.get("max_followed_links", 5))
            for link in brief["external_links"][:max_follow]:
                try:
                    log(f"[preparer] following: {link}")
                    linked_html = follow_fetcher.get(link)
                    linked = pparse.parse_campaign_brief(linked_html, link)
                    for plat in ("twitch", "youtube", "kick"):
                        ch[plat] = sorted(set(ch[plat]) | set(linked["channels"][plat]))
                    # Also pick up any restrictions/game context mentioned on linked pages
                    brief["requirements"]["game_context"] = (
                        brief["requirements"]["game_context"]
                        + linked["requirements"]["game_context"]
                    )[:8]
                    brief["requirements"]["restrictions"] = (
                        brief["requirements"]["restrictions"]
                        + linked["requirements"]["restrictions"]
                    )[:15]
                except Exception as e:  # noqa: BLE001
                    log(f"[preparer] could not follow {link}: {e}")
        finally:
            follow_fetcher.close()

    log(f"[preparer] auto-discovery — "
        f"twitch={ch['twitch']}  youtube={ch['youtube']}  kick={ch['kick']}")

    # --- 5. MANUAL GATE ---
    # Collect the lines to parse: prompt interactively, use pre-supplied list, or skip.
    if manual_inputs is None:
        raw_lines = _prompt_gate(ch, log)
    else:
        raw_lines = list(manual_inputs)

    manual: dict[str, Any] = {"channels": {"twitch": [], "youtube": [], "kick": []},
                               "direct_vods": [], "direct_urls": [],
                               "drive_links": [], "unrecognised": []}
    if raw_lines:
        manual = pparse.parse_manual_input(raw_lines)
        # Merge manual channels into auto-discovered set
        for plat in ("twitch", "youtube", "kick"):
            ch[plat] = sorted(set(ch[plat]) | set(manual["channels"][plat]))
        added = (manual["direct_vods"] + manual["direct_urls"]
                 + [f"twitch/{c}" for c in manual["channels"]["twitch"]]
                 + [f"youtube/{c}" for c in manual["channels"]["youtube"]]
                 + [f"kick/{c}" for c in manual["channels"]["kick"]])
        if manual["drive_links"]:
            log(f"[preparer] Drive links noted ({len(manual['drive_links'])}): "
                + ", ".join(manual["drive_links"]))
        if manual["unrecognised"]:
            log(f"[preparer] could not parse: {manual['unrecognised']}")
        log(f"[preparer] manual gate added: {[s.get('vod_id') or s.get('url') or s for s in added]}")

    log(f"[preparer] final channels — "
        f"twitch={ch['twitch']}  youtube={ch['youtube']}  kick={ch['kick']}")

    # --- 6. Discover VODs ---
    # Direct VODs/URLs from the manual gate come first (user knows best).
    all_sources: list[dict[str, Any]] = list(manual.get("direct_vods", []))
    all_sources.extend(manual.get("direct_urls", []))

    cid_, csec = Config.secret("TWITCH_CLIENT_ID"), Config.secret("TWITCH_CLIENT_SECRET")
    if ch["twitch"]:
        if cid_ and csec:
            helix = Helix(cid_, csec)
            tw = psources.twitch_vods(
                helix,
                ch["twitch"],
                lookback_days=int(pr.get("vod_lookback_days", 14)),
                min_hours=float(pr.get("min_vod_hours", 1.0)),
                max_per_channel=int(pr.get("max_vods_per_channel", 3)),
                log=log,
            )
            all_sources.extend(tw[:int(pr.get("max_sources", 10))])
        else:
            log("[preparer] TWITCH_CLIENT_ID/SECRET not set — Twitch VODs can't be auto-discovered; "
                "you can still run:  clipper ingest twitch <VOD_ID>")

    all_sources.extend(psources.youtube_sources(ch["youtube"]))
    all_sources.extend(psources.kick_sources(ch["kick"]))

    # --- 7. Build output ---
    ingest_cmds = [s["ingest_cmd"] for s in all_sources if s.get("ingest_cmd")]
    auto_cmds = [s["auto_cmd"] for s in all_sources if s.get("auto_cmd")]

    out: dict[str, Any] = {
        "campaign_id": campaign_id,
        "campaign_title": title,
        "campaign_url": campaign_url,
        "channels": ch,
        "requirements": brief["requirements"],
        "external_links_followed": brief["external_links"],
        "manual_additions": {
            "raw_lines": raw_lines,
            "drive_links": manual.get("drive_links", []),
            "direct_vods": manual.get("direct_vods", []),
            "direct_urls": manual.get("direct_urls", []),
        },
        "sources": all_sources,
        "ingest_commands": ingest_cmds,
        "auto_commands": auto_cmds,
    }

    outfile = cfg.data_dir / f"prepare_{campaign_id}.json"
    outfile.write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")
    log(f"[preparer] brief written → {outfile}")
    out["brief_path"] = str(outfile)
    return out
