"""Minimal Twitch Helix client (app access token, client-credentials flow)."""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

import httpx

HELIX = "https://api.twitch.tv/helix"


def parse_ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def parse_duration(s: str) -> int:
    """Helix video duration like '3h2m15s' -> seconds."""
    total, num = 0, ""
    for ch in s:
        if ch.isdigit():
            num += ch
        else:
            total += int(num or 0) * {"h": 3600, "m": 60, "s": 1}[ch]
            num = ""
    return total


class Helix:
    def __init__(self, client_id: str, client_secret: str):
        self.client_id = client_id
        self.client_secret = client_secret
        self._token: str | None = None
        self._exp = 0.0
        self.http = httpx.Client(timeout=30.0)

    def _auth(self) -> dict[str, str]:
        if not self._token or time.time() > self._exp - 60:
            r = self.http.post("https://id.twitch.tv/oauth2/token", params={
                "client_id": self.client_id, "client_secret": self.client_secret,
                "grant_type": "client_credentials"})
            r.raise_for_status()
            j = r.json()
            self._token, self._exp = j["access_token"], time.time() + j["expires_in"]
        return {"Client-Id": self.client_id, "Authorization": f"Bearer {self._token}"}

    def _get(self, path: str, params: dict[str, Any]) -> dict:
        for attempt in range(4):
            r = self.http.get(HELIX + path, params=params, headers=self._auth())
            if r.status_code == 429:
                reset = float(r.headers.get("Ratelimit-Reset", time.time() + 2))
                time.sleep(max(1.0, reset - time.time()))
                continue
            r.raise_for_status()
            return r.json()
        r.raise_for_status()
        return {}

    def _paged(self, path: str, params: dict[str, Any], limit: int = 1000) -> Iterator[dict]:
        params = {**params, "first": 100}
        n = 0
        while True:
            j = self._get(path, params)
            for item in j.get("data", []):
                yield item
                n += 1
                if n >= limit:
                    return
            cur = (j.get("pagination") or {}).get("cursor")
            if not cur:
                return
            params["after"] = cur

    # -- public helpers -------------------------------------------------------------------------

    def user(self, login: str) -> dict | None:
        data = self._get("/users", {"login": login.lower()}).get("data", [])
        return data[0] if data else None

    def video(self, video_id: str) -> dict | None:
        data = self._get("/videos", {"id": video_id}).get("data", [])
        return data[0] if data else None

    def archives(self, user_id: str, since_days: int) -> list[dict]:
        cutoff = datetime.now(timezone.utc) - timedelta(days=since_days)
        out = []
        for v in self._paged("/videos", {"user_id": user_id, "type": "archive"}, limit=100):
            if parse_ts(v["created_at"]) < cutoff:
                break
            out.append(v)
        return out

    def clips(self, broadcaster_id: str, started: datetime, ended: datetime, limit: int = 1000) -> list[dict]:
        return list(self._paged("/clips", {
            "broadcaster_id": broadcaster_id,
            "started_at": started.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "ended_at": ended.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        }, limit=limit))
