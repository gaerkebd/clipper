"""Agent 4: Discord notifier — push unnotified clips to a Discord channel for human review."""
from __future__ import annotations

import json
from pathlib import Path

import httpx

from ..config import Config
from .. import db


def _bot_headers(token: str) -> dict:
    return {"Authorization": f"Bot {token}", "User-Agent": "clipper-discord-agent/1.0"}


def _send_clip(channel_id: str, headers: dict, clip: dict, out_dir: Path) -> str | None:
    """POST one clip embed (+attachment) to Discord. Returns the message snowflake or None on error."""
    clip_id = clip["clip_id"]
    meta_path = out_dir / clip_id / "meta.json"
    meta: dict = {}
    if meta_path.exists():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))

    score = meta.get("score", "?")
    hook = clip["hook"] or meta.get("hook", "")
    post_text = clip["post_text"] or meta.get("post_text", "")
    layout = clip["layout"] or ""
    caption_style = clip["caption_style"] or ""

    embed = {
        "title": f"Clip ready: `{clip_id}`",
        "description": f"**Hook:** {hook}\n\n**Caption:**\n{post_text}",
        "color": 0x5865F2,
        "fields": [
            {"name": "Layout", "value": layout or "—", "inline": True},
            {"name": "Style", "value": caption_style or "—", "inline": True},
            {"name": "Score", "value": str(score), "inline": True},
        ],
        "footer": {"text": "Reply 'keep' or 'reject' (or !keep / !reject <clip_id>)"},
    }

    # Prefer preview PNG; fall back to the mp4 (≤25 MB Discord free limit)
    attachment_path: Path | None = None
    for candidate in (out_dir / clip_id / "layout_preview.png", Path(clip["file"] or "")):
        if candidate and Path(candidate).exists():
            attachment_path = Path(candidate)
            break

    url = f"https://discord.com/api/v10/channels/{channel_id}/messages"

    if attachment_path:
        with open(attachment_path, "rb") as fh:
            files = {"file": (attachment_path.name, fh, "application/octet-stream")}
            data = {"payload_json": json.dumps({"embeds": [embed]})}
            resp = httpx.post(url, headers=headers, data=data, files=files, timeout=60)
    else:
        resp = httpx.post(url, headers=headers, json={"embeds": [embed]}, timeout=15)

    if resp.status_code not in (200, 201):
        print(f"  [discord] ERROR sending {clip_id}: {resp.status_code} {resp.text[:200]}")
        return None

    return str(resp.json()["id"])


def notify_queue(cfg: "Config") -> dict:
    """Find all review clips with discord_notification=0 and post them to Discord."""
    dc = cfg.get("discord", {})
    if not dc.get("enabled", True):
        print("[discord] disabled in config — skipping")
        return {"sent": 0, "skipped": 0}

    token = Config.secret("DISCORD_BOT_TOKEN")
    channel_id = Config.secret("DISCORD_CHANNEL_ID")
    if not token or not channel_id:
        raise RuntimeError("DISCORD_BOT_TOKEN and DISCORD_CHANNEL_ID must be set in .env")

    headers = _bot_headers(token)
    out_dir = cfg.data_dir / "out"
    conn = db.connect(cfg.data_dir)

    rows = conn.execute(
        "SELECT * FROM clips WHERE status='review' AND (discord_notification IS NULL OR discord_notification=0)"
    ).fetchall()

    if not rows:
        print("[discord] No unnotified clips in queue.")
        return {"sent": 0, "skipped": 0}

    sent = 0
    for row in rows:
        clip = dict(row)
        clip_id = clip["clip_id"]
        print(f"  [discord] Sending notification for {clip_id} …")
        msg_id = _send_clip(channel_id, headers, clip, out_dir)
        if msg_id:
            conn.execute(
                "UPDATE clips SET discord_notification=1, discord_message_id=?, discord_notified_at=? WHERE clip_id=?",
                (msg_id, db.utcnow(), clip_id),
            )
            conn.commit()
            print(f"  [discord] ✓ {clip_id} → message {msg_id}")
            sent += 1
        else:
            print(f"  [discord] ✗ {clip_id} failed — skipping")

    print(f"\n[discord] Done: {sent}/{len(rows)} clips notified.")
    return {"sent": sent, "skipped": len(rows) - sent}


def print_status(cfg: "Config") -> None:
    """Print a summary table of Discord notification + approval status."""
    conn = db.connect(cfg.data_dir)
    rows = conn.execute(
        "SELECT clip_id, status, discord_notification, discord_message_id, human_decision_keep, "
        "human_decision_at, tiktok_publish_id FROM clips ORDER BY created DESC"
    ).fetchall()

    if not rows:
        print("No clips in DB.")
        return

    print(f"\n{'clip_id':<22} {'status':>8}  {'notified':>8}  {'approved':>8}  {'tiktok_id'}")
    print("-" * 75)
    for r in rows:
        notif = "yes" if r["discord_notification"] else "no"
        approv = "yes" if r["human_decision_keep"] else ("no" if r["discord_notification"] else "—")
        tt = r["tiktok_publish_id"] or "—"
        print(f"{r['clip_id']:<22} {r['status']:>8}  {notif:>8}  {approv:>8}  {tt}")
