"""Polite HTTP fetching for the Scout: robots.txt check, fixed delay, honest UA, raw snapshots on disk."""
from __future__ import annotations

import time
from pathlib import Path
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx


class PoliteFetcher:
    def __init__(self, user_agent: str, delay_s: float, raw_dir: Path):
        self.ua = user_agent
        self.delay_s = delay_s
        self.raw_dir = Path(raw_dir)
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self._last = 0.0
        self._robots: dict[str, RobotFileParser] = {}
        self.client = httpx.Client(
            headers={"User-Agent": user_agent, "Accept": "text/html,application/json"},
            timeout=30.0,
            follow_redirects=True,
        )

    def _allowed(self, url: str) -> bool:
        host = urlparse(url)
        base = f"{host.scheme}://{host.netloc}"
        if base not in self._robots:
            rp = RobotFileParser()
            try:
                r = self.client.get(base + "/robots.txt")
                rp.parse(r.text.splitlines() if r.status_code == 200 else [])
            except httpx.HTTPError:
                rp.parse([])
            self._robots[base] = rp
        return self._robots[base].can_fetch(self.ua, url)

    def get(self, url: str, save_as: str | None = None) -> str:
        if not self._allowed(url):
            raise PermissionError(f"robots.txt disallows {url}; not fetching.")
        wait = self.delay_s - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        for attempt in range(3):
            r = self.client.get(url)
            self._last = time.monotonic()
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(self.delay_s * (2 ** (attempt + 1)))
                continue
            r.raise_for_status()
            if save_as:
                (self.raw_dir / save_as).write_text(r.text, encoding="utf-8")
            return r.text
        r.raise_for_status()
        return r.text

    def close(self) -> None:
        self.client.close()
