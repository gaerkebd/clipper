"""TikTok Content Posting API client.

Flow:
  1. init_upload()       — POST /v2/post/publish/inbox/video/init/
                           Returns (publish_id, upload_url)
  2. upload_chunks()     — PUT chunks to upload_url with Content-Range headers
  3. get_upload_status() — POST /v2/post/publish/status/fetch/
                           Polls until PUBLISH_COMPLETE or error

OAuth tokens are read from .env (TIKTOK_ACCESS_TOKEN).  Run `clipper poster auth`
to complete the initial OAuth2 flow and populate those values.
"""
from __future__ import annotations

import math
import time
from pathlib import Path

import httpx

_BASE = "https://open.tiktokapis.com/v2"
_TIMEOUT = 30


class TikTokClient:
    def __init__(self, access_token: str, chunk_size_mb: int = 10, max_retries: int = 3):
        self.access_token = access_token
        self.chunk_size = chunk_size_mb * 1024 * 1024
        self.max_retries = max_retries

    def _auth_headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json; charset=UTF-8",
        }

    # ------------------------------------------------------------------
    # 1. Init upload
    # ------------------------------------------------------------------

    def init_upload(self, video_path: Path) -> tuple[str, str]:
        """Initialize a TikTok inbox draft upload.

        Returns (publish_id, upload_url).
        """
        video_size = video_path.stat().st_size
        total_chunk_count = max(1, math.ceil(video_size / self.chunk_size))
        chunk_size = min(self.chunk_size, video_size)

        payload = {
            "source_info": {
                "source": "FILE_UPLOAD",
                "video_size": video_size,
                "chunk_size": chunk_size,
                "total_chunk_count": total_chunk_count,
            }
        }

        resp = httpx.post(
            f"{_BASE}/post/publish/inbox/video/init/",
            headers=self._auth_headers(),
            json=payload,
            timeout=_TIMEOUT,
        )
        resp.raise_for_status()
        body = resp.json()

        err = body.get("error", {})
        if err.get("code", "ok") != "ok":
            raise RuntimeError(f"TikTok init_upload error: {err}")

        data = body["data"]
        return data["publish_id"], data["upload_url"]

    # ------------------------------------------------------------------
    # 2. Upload chunks
    # ------------------------------------------------------------------

    def upload_chunks(self, upload_url: str, video_path: Path) -> None:
        """Stream video file to TikTok in chunks using Content-Range PUT requests."""
        video_size = video_path.stat().st_size
        total_chunks = max(1, math.ceil(video_size / self.chunk_size))

        with open(video_path, "rb") as fh:
            for chunk_idx in range(total_chunks):
                start = chunk_idx * self.chunk_size
                end = min(start + self.chunk_size, video_size) - 1
                chunk_data = fh.read(end - start + 1)

                headers = {
                    "Content-Type": "video/mp4",
                    "Content-Range": f"bytes {start}-{end}/{video_size}",
                    "Content-Length": str(len(chunk_data)),
                }

                for attempt in range(1, self.max_retries + 1):
                    resp = httpx.put(
                        upload_url,
                        headers=headers,
                        content=chunk_data,
                        timeout=120,
                    )
                    if resp.status_code in (200, 201, 206):
                        print(f"  [tiktok] chunk {chunk_idx + 1}/{total_chunks} uploaded "
                              f"({len(chunk_data) // 1024} KB)")
                        break
                    if attempt == self.max_retries:
                        resp.raise_for_status()
                    print(f"  [tiktok] chunk {chunk_idx + 1} attempt {attempt} failed "
                          f"({resp.status_code}), retrying …")
                    time.sleep(2 ** attempt)

    # ------------------------------------------------------------------
    # 3. Poll status
    # ------------------------------------------------------------------

    def get_upload_status(self, publish_id: str) -> dict:
        """Fetch the current upload/publish status for publish_id."""
        resp = httpx.post(
            f"{_BASE}/post/publish/status/fetch/",
            headers=self._auth_headers(),
            json={"publish_id": publish_id},
            timeout=_TIMEOUT,
        )
        resp.raise_for_status()
        return resp.json()

    def wait_for_completion(self, publish_id: str, poll_interval: int = 5, max_wait: int = 120) -> dict:
        """Poll status until PUBLISH_COMPLETE or error. Returns final status dict."""
        deadline = time.time() + max_wait
        while time.time() < deadline:
            status = self.get_upload_status(publish_id)
            status_str = (status.get("data") or {}).get("status", "")
            print(f"  [tiktok] status: {status_str}")
            if status_str == "PUBLISH_COMPLETE":
                return status
            if "FAIL" in status_str or "ERROR" in status_str:
                raise RuntimeError(f"TikTok upload failed: {status}")
            time.sleep(poll_interval)
        raise TimeoutError(f"TikTok upload did not complete within {max_wait}s (publish_id={publish_id})")


# ------------------------------------------------------------------
# OAuth2 helpers
# ------------------------------------------------------------------

def build_auth_url(client_key: str, redirect_uri: str, state: str = "clipper") -> str:
    """Return the TikTok OAuth2 authorization URL for the user to open."""
    import urllib.parse
    params = {
        "client_key": client_key,
        "scope": "video.upload",
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "state": state,
    }
    return "https://www.tiktok.com/v2/auth/authorize/?" + urllib.parse.urlencode(params)


def exchange_code(client_key: str, client_secret: str, code: str, redirect_uri: str) -> dict:
    """Exchange the OAuth2 authorization code for access + refresh tokens."""
    resp = httpx.post(
        "https://open.tiktokapis.com/v2/oauth/token/",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data={
            "client_key": client_key,
            "client_secret": client_secret,
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
        },
        timeout=_TIMEOUT,
    )
    resp.raise_for_status()
    return resp.json()
