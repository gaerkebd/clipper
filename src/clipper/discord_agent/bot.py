"""Discord approval listener bot for Agent 4.

Runs a persistent discord.py client that watches the configured channel and
maps user replies/reactions to DB updates:
  - "keep" / "yes" / "approve" / !keep <clip_id>  → human_decision_keep = 1
  - "reject" / "no" / "skip"  / !reject <clip_id> → status = 'rejected'

The bot resolves which clip a reply refers to by:
  1. Checking if the reply references a known discord_message_id in the DB.
  2. Parsing an explicit clip_id from !keep / !reject commands.
"""
from __future__ import annotations

import asyncio
import re

import discord

from ..config import Config
from .. import db


APPROVE_RE = re.compile(r"\b(keep|yes|approve|✅)\b", re.IGNORECASE)
REJECT_RE = re.compile(r"\b(reject|no|skip|❌)\b", re.IGNORECASE)
KEEP_CMD = re.compile(r"^!keep\s+(\S+)", re.IGNORECASE)
REJECT_CMD = re.compile(r"^!reject\s+(\S+)", re.IGNORECASE)


class ApprovalBot(discord.Client):
    def __init__(self, cfg: "Config"):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(intents=intents)
        self.cfg = cfg
        self.channel_id = int(Config.secret("DISCORD_CHANNEL_ID") or "0")

    async def on_ready(self):
        print(f"[discord-bot] Logged in as {self.user} — listening for approvals …")
        print(f"[discord-bot] Channel: {self.channel_id}")
        print(f"[discord-bot] Reply 'keep' or 'reject' to a clip notification, or use:")
        print(f"[discord-bot]   !keep <clip_id>   !reject <clip_id>")

    async def on_message(self, message: discord.Message):
        if message.author.bot:
            return
        if message.channel.id != self.channel_id:
            return

        content = message.content.strip()
        conn = db.connect(self.cfg.data_dir)

        # --- Explicit commands take precedence ---
        m = KEEP_CMD.match(content)
        if m:
            await self._approve(conn, message, clip_id=m.group(1))
            return

        m = REJECT_CMD.match(content)
        if m:
            await self._reject(conn, message, clip_id=m.group(1))
            return

        # --- Reply-based commands: resolve clip via referenced message ---
        ref_msg_id = str(message.reference.message_id) if message.reference else None
        if not ref_msg_id:
            return  # ignore non-reply messages that aren't explicit commands

        clip_id = self._clip_id_for_msg(conn, ref_msg_id)
        if not clip_id:
            return  # reply is to something other than a clip notification

        if APPROVE_RE.search(content):
            await self._approve(conn, message, clip_id=clip_id)
        elif REJECT_RE.search(content):
            await self._reject(conn, message, clip_id=clip_id)

    # ------------------------------------------------------------------

    def _clip_id_for_msg(self, conn, discord_message_id: str) -> str | None:
        row = conn.execute(
            "SELECT clip_id FROM clips WHERE discord_message_id=?", (discord_message_id,)
        ).fetchone()
        return row["clip_id"] if row else None

    async def _approve(self, conn, message: discord.Message, clip_id: str):
        n = conn.execute(
            "UPDATE clips SET human_decision_keep=1, human_decision_at=? WHERE clip_id=?",
            (db.utcnow(), clip_id),
        ).rowcount
        conn.commit()
        if n:
            print(f"[discord-bot] ✅ {clip_id} approved by {message.author}")
            await message.reply(f"✅ `{clip_id}` approved — will be queued for TikTok upload.")
        else:
            await message.reply(f"⚠️ Clip `{clip_id}` not found in DB.")

    async def _reject(self, conn, message: discord.Message, clip_id: str):
        n = conn.execute(
            "UPDATE clips SET status='rejected' WHERE clip_id=?", (clip_id,)
        ).rowcount
        conn.commit()
        if n:
            print(f"[discord-bot] ❌ {clip_id} rejected by {message.author}")
            await message.reply(f"❌ `{clip_id}` rejected.")
        else:
            await message.reply(f"⚠️ Clip `{clip_id}` not found in DB.")


def run_listener(cfg: "Config") -> None:
    """Block and run the approval listener bot until interrupted."""
    token = Config.secret("DISCORD_BOT_TOKEN")
    if not token:
        raise RuntimeError("DISCORD_BOT_TOKEN must be set in .env")
    bot = ApprovalBot(cfg)
    bot.run(token)
