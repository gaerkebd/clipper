"""Agent 5: TikTok poster — upload Discord-approved clips to TikTok inbox as drafts."""
from __future__ import annotations

import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from ..config import Config
from .. import db
from .tiktok import TikTokClient, build_auth_url, exchange_code


def upload_approved(cfg: "Config") -> dict:
    """Upload all clips where human_decision_keep=1 and tiktok_publish_id IS NULL."""
    tc = cfg.get("tiktok", {})
    if not tc.get("enabled", True):
        print("[poster] TikTok poster disabled in config — skipping")
        return {"uploaded": 0, "skipped": 0}

    access_token = Config.secret("TIKTOK_ACCESS_TOKEN")
    if not access_token:
        raise RuntimeError(
            "TIKTOK_ACCESS_TOKEN not set. Run `clipper poster auth` first."
        )

    client = TikTokClient(
        access_token=access_token,
        chunk_size_mb=tc.get("chunk_size_mb", 10),
        max_retries=tc.get("max_retries", 3),
    )

    conn = db.connect(cfg.data_dir)
    rows = conn.execute(
        "SELECT * FROM clips WHERE human_decision_keep=1 AND (tiktok_publish_id IS NULL OR tiktok_publish_id='')"
    ).fetchall()

    if not rows:
        print("[poster] No approved clips waiting for TikTok upload.")
        return {"uploaded": 0, "skipped": 0}

    uploaded = 0
    for row in rows:
        clip_id = row["clip_id"]
        video_path = Path(row["file"] or "")

        if not video_path.exists():
            print(f"  [poster] ✗ {clip_id}: mp4 not found at {video_path} — skipping")
            continue

        print(f"  [poster] Uploading {clip_id} ({video_path.stat().st_size // 1024} KB) …")
        try:
            publish_id, upload_url = client.init_upload(video_path)
            print(f"  [poster] publish_id={publish_id}")
            client.upload_chunks(upload_url, video_path)

            # Wait for TikTok to confirm receipt
            try:
                client.wait_for_completion(publish_id, max_wait=120)
            except TimeoutError as e:
                print(f"  [poster] ⚠ {clip_id}: {e} (recorded anyway)")

            conn.execute(
                "UPDATE clips SET tiktok_publish_id=?, tiktok_upload_at=? WHERE clip_id=?",
                (publish_id, db.utcnow(), clip_id),
            )
            conn.commit()
            print(f"  [poster] ✓ {clip_id} → TikTok inbox (publish_id={publish_id})")
            uploaded += 1

        except Exception as exc:  # noqa: BLE001
            print(f"  [poster] ✗ {clip_id} upload failed: {exc}")

    print(f"\n[poster] Done: {uploaded}/{len(rows)} clips uploaded.")
    return {"uploaded": uploaded, "skipped": len(rows) - uploaded}


def run_auth(cfg: "Config") -> None:
    """Interactive OAuth2 flow: open browser → capture callback → print tokens."""
    tc = cfg.get("tiktok", {})
    client_key = Config.secret("TIKTOK_CLIENT_KEY")
    client_secret = Config.secret("TIKTOK_CLIENT_SECRET")
    redirect_uri = tc.get("oauth_redirect_uri", "http://localhost:8080/callback")

    if not client_key or not client_secret:
        raise RuntimeError(
            "TIKTOK_CLIENT_KEY and TIKTOK_CLIENT_SECRET must be set in .env\n"
            "Register your app at https://developers.tiktok.com/"
        )

    auth_url = build_auth_url(client_key, redirect_uri, state="clipper")
    print(f"\n[poster-auth] Opening browser for TikTok authorization …")
    print(f"[poster-auth] If the browser doesn't open, visit:\n  {auth_url}\n")
    webbrowser.open(auth_url)

    # Spin up a one-shot local HTTP server to capture the callback
    captured: dict = {}

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            qs = parse_qs(urlparse(self.path).query)
            captured["code"] = (qs.get("code") or [""])[0]
            captured["error"] = (qs.get("error") or [""])[0]
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"<h1>Authorized! You can close this tab.</h1>")

        def log_message(self, *args):
            pass  # silence access log

    host, port = "localhost", int(redirect_uri.rsplit(":", 1)[-1].split("/")[0])
    print(f"[poster-auth] Waiting for callback on {redirect_uri} …")
    server = HTTPServer((host, port), _Handler)
    server.handle_request()  # blocks until one request arrives

    if captured.get("error"):
        raise RuntimeError(f"TikTok OAuth error: {captured['error']}")

    code = captured.get("code")
    if not code:
        raise RuntimeError("No authorization code received — did you approve the app?")

    print(f"[poster-auth] Got code, exchanging for tokens …")
    tokens = exchange_code(client_key, client_secret, code, redirect_uri)

    access_token = tokens.get("access_token", "")
    refresh_token = tokens.get("refresh_token", "")

    print("\n[poster-auth] ✓ Tokens received. Add these to your .env:\n")
    print(f"  TIKTOK_ACCESS_TOKEN={access_token}")
    print(f"  TIKTOK_REFRESH_TOKEN={refresh_token}")
    print("\n[poster-auth] Then run `clipper poster upload` to start uploading.")


def print_status(cfg: "Config") -> None:
    """Print upload status of all Discord-approved clips."""
    conn = db.connect(cfg.data_dir)
    rows = conn.execute(
        "SELECT clip_id, status, human_decision_keep, tiktok_publish_id, tiktok_upload_at "
        "FROM clips ORDER BY created DESC"
    ).fetchall()

    if not rows:
        print("No clips in DB.")
        return

    print(f"\n{'clip_id':<22} {'status':>8}  {'approved':>8}  {'tiktok_publish_id':<40}  uploaded_at")
    print("-" * 100)
    for r in rows:
        approv = "yes" if r["human_decision_keep"] else "no"
        pub_id = r["tiktok_publish_id"] or "—"
        up_at = r["tiktok_upload_at"] or "—"
        print(f"{r['clip_id']:<22} {r['status']:>8}  {approv:>8}  {pub_id:<40}  {up_at}")
