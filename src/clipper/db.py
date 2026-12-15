"""SQLite store. Saturation is a time series, so every Scout run appends a snapshot."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS campaigns (
    id            TEXT PRIMARY KEY,
    title         TEXT,
    org           TEXT,
    url           TEXT,
    content_type  TEXT,           -- clipping | ugc | unknown
    niche         TEXT,
    platforms     TEXT,           -- JSON list, from the brief
    brief         TEXT,           -- brief text, from the campaign page
    first_seen    TEXT,
    last_seen     TEXT
);

CREATE TABLE IF NOT EXISTS snapshots (
    campaign_id   TEXT NOT NULL REFERENCES campaigns(id),
    ts            TEXT NOT NULL,  -- UTC ISO
    rate_low      REAL,           -- $ per 1k views (low end if a range)
    rate_high     REAL,
    spent_usd     REAL,           -- "$2,753 / $5,000" -> 2753
    budget_usd    REAL,           --                   -> 5000
    trailing_n    REAL,           -- unlabeled trailing count (submissions? participants?)
    raw           TEXT,           -- JSON of the parsed row, for re-parsing later
    PRIMARY KEY (campaign_id, ts)
);

CREATE TABLE IF NOT EXISTS scout_runs (
    ts            TEXT PRIMARY KEY,
    n_campaigns   INTEGER,
    n_passed      INTEGER,
    recommendation TEXT           -- JSON from the recommender
);

CREATE TABLE IF NOT EXISTS candidates (
    vod_id        TEXT NOT NULL,
    rank          INTEGER NOT NULL,
    start_s       REAL,
    end_s         REAL,
    peak_s        REAL,
    score         REAL,
    features      TEXT,           -- JSON feature vector at the peak (training data for the ranker later)
    created       TEXT,
    PRIMARY KEY (vod_id, rank)
);

CREATE TABLE IF NOT EXISTS clips (
    clip_id               TEXT PRIMARY KEY,
    vod_id                TEXT,
    rank                  INTEGER,
    layout                TEXT,
    caption_style         TEXT,
    hook                  TEXT,
    post_text             TEXT,
    file                  TEXT,
    created               TEXT,
    status                TEXT DEFAULT 'review',   -- review | posted | rejected
    tiktok_url            TEXT,
    campaign_id           TEXT,
    posted_at             TEXT,
    views_24h             INTEGER,
    views_72h             INTEGER,
    -- Agent 4: Discord notification + human approval
    discord_notification  INTEGER DEFAULT 0,       -- 0=not sent, 1=sent
    discord_message_id    TEXT,                    -- Discord message snowflake
    discord_notified_at   TEXT,                    -- UTC ISO
    human_decision_keep   INTEGER DEFAULT 0,       -- 0=pending/rejected, 1=approved
    human_decision_at     TEXT,                    -- UTC ISO
    -- Agent 5: TikTok upload
    tiktok_publish_id     TEXT,                    -- publish_id from TikTok API /init/
    tiktok_upload_at      TEXT                     -- UTC ISO when upload completed
);
"""

# Columns added after the initial schema (for existing databases).
_MIGRATIONS = [
    "ALTER TABLE clips ADD COLUMN discord_notification  INTEGER DEFAULT 0",
    "ALTER TABLE clips ADD COLUMN discord_message_id    TEXT",
    "ALTER TABLE clips ADD COLUMN discord_notified_at   TEXT",
    "ALTER TABLE clips ADD COLUMN human_decision_keep   INTEGER DEFAULT 0",
    "ALTER TABLE clips ADD COLUMN human_decision_at     TEXT",
    "ALTER TABLE clips ADD COLUMN tiktok_publish_id     TEXT",
    "ALTER TABLE clips ADD COLUMN tiktok_upload_at      TEXT",
]


def _migrate(conn: sqlite3.Connection) -> None:
    """Add any columns that don't yet exist (idempotent)."""
    for stmt in _MIGRATIONS:
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass  # column already exists
    conn.commit()


def utcnow() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def connect(data_dir: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(Path(data_dir) / "clipper.db")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def upsert_campaign(conn: sqlite3.Connection, c: dict, ts: str) -> None:
    conn.execute(
        """INSERT INTO campaigns (id, title, org, url, content_type, niche, platforms, brief, first_seen, last_seen)
           VALUES (:id, :title, :org, :url, :content_type, :niche, :platforms, :brief, :ts, :ts)
           ON CONFLICT(id) DO UPDATE SET
             title=excluded.title, org=excluded.org, url=excluded.url,
             content_type=COALESCE(excluded.content_type, campaigns.content_type),
             niche=COALESCE(excluded.niche, campaigns.niche),
             platforms=COALESCE(excluded.platforms, campaigns.platforms),
             brief=COALESCE(excluded.brief, campaigns.brief),
             last_seen=excluded.last_seen""",
        {
            "id": c["id"], "title": c.get("title"), "org": c.get("org"), "url": c.get("url"),
            "content_type": c.get("content_type"), "niche": c.get("niche"),
            "platforms": json.dumps(c["platforms"]) if c.get("platforms") else None,
            "brief": c.get("brief"), "ts": ts,
        },
    )


def add_snapshot(conn: sqlite3.Connection, c: dict, ts: str) -> None:
    conn.execute(
        """INSERT OR REPLACE INTO snapshots
           (campaign_id, ts, rate_low, rate_high, spent_usd, budget_usd, trailing_n, raw)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (c["id"], ts, c.get("rate_low"), c.get("rate_high"), c.get("spent_usd"),
         c.get("budget_usd"), c.get("trailing_n"), json.dumps(c, default=str)),
    )


def history(conn: sqlite3.Connection, campaign_id: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT ts, spent_usd, budget_usd, trailing_n FROM snapshots WHERE campaign_id=? ORDER BY ts",
        (campaign_id,),
    ).fetchall()
