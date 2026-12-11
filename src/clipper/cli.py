"""clipper CLI. Run `clipper --help`."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Optional

import typer

from .config import Config, load_config

app = typer.Typer(add_completion=False, help="Streamer/gaming clipping pipeline.")
scout_app = typer.Typer(help="Agent 1: find campaigns worth clipping.")
ingest_app = typer.Typer(help="Agent 3: find highlight windows in a VOD.")
app.add_typer(scout_app, name="scout")
app.add_typer(ingest_app, name="ingest")

CFG = typer.Option("config.yaml", "--config", "-c", help="Path to config.yaml")


@app.command()
def doctor(config: str = CFG):
    """Check tools, keys and hardware."""
    import platform
    cfg = load_config(config)
    ic = cfg["ingest"]
    tdl = cfg.tool(ic["twitch_downloader_cli"])
    rows = [
        ("ffmpeg", bool(shutil.which(cfg.tool(ic["ffmpeg"])) or Path(cfg.tool(ic["ffmpeg"])).exists())),
        ("ffprobe", bool(shutil.which("ffprobe"))),
        ("TwitchDownloaderCLI", bool(shutil.which(tdl) or Path(tdl).exists())),
        ("deno (YouTube downloads need it)", bool(shutil.which("deno"))),
        ("ANTHROPIC_API_KEY (optional)", bool(Config.secret("ANTHROPIC_API_KEY"))),
        ("TWITCH_CLIENT_ID/SECRET (optional)", bool(Config.secret("TWITCH_CLIENT_ID") and Config.secret("TWITCH_CLIENT_SECRET"))),
    ]
    if shutil.which("fc-list"):
        fams = subprocess.run(["fc-list", ":", "family"], capture_output=True, text=True).stdout.lower()
        for font in sorted(set((cfg["editor"].get("fonts") or {}).values())):
            rows.append((f"font: {font}", font.lower() in fams))
    if "microsoft" in platform.uname().release.lower():
        typer.echo("  WSL detected")
        if str(cfg.root).startswith("/mnt/"):
            typer.echo("  !! repo is on a Windows drive (/mnt/...): move it to your Linux home (~/clipper) for speed")
    for mod in ("yt_dlp", "faster_whisper"):
        try:
            __import__(mod)
            rows.append((mod, True))
        except ImportError:
            rows.append((mod, False))
    if cfg["packager"].get("backend") == "ollama":
        import httpx
        try:
            httpx.get(cfg["packager"]["ollama_url"] + "/api/tags", timeout=3).raise_for_status()
            rows.append(("Ollama server", True))
        except Exception:  # noqa: BLE001
            rows.append(("Ollama server (packager falls back to template)", False))
    for name, ok in rows:
        typer.echo(f"  {'OK ' if ok else '-- '} {name}")
    typer.echo("  (TwitchDownloaderCLI is only needed for Twitch chat; ANTHROPIC/TWITCH keys are optional)")
    smi = shutil.which("nvidia-smi")
    if smi:
        r = subprocess.run([smi, "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader"],
                           capture_output=True, text=True)
        typer.echo(f"  GPU: {r.stdout.strip() or 'nvidia-smi returned nothing'}")
    else:
        typer.echo("  GPU: nvidia-smi not found (CPU mode)")


# ------------------------------------------------------------------------------------------- scout

@scout_app.command("run")
def scout_run(config: str = CFG,
              html_file: Optional[Path] = typer.Option(None, help="Parse a saved Discover HTML instead of fetching"),
              no_llm: bool = typer.Option(False, help="Skip the Claude recommendation"),
              offline: bool = typer.Option(False, help="No network at all (implies parsing --html-file only)")):
    """Fetch Content Rewards, score campaigns, recommend a niche/streamer."""
    from .scout.run import run_scout
    cfg = load_config(config)
    rep = run_scout(cfg, html_file=html_file, offline=offline, use_llm=not no_llm)
    _print_scout(rep)


@scout_app.command("dump")
def scout_dump(config: str = CFG):
    """Save the raw Discover HTML (+ the first campaign page) so the parser can be tuned offline."""
    from .scout.fetch import PoliteFetcher
    from .scout.parse import CAMPAIGN_HREF_RE
    cfg = load_config(config)
    sc = cfg["scout"]
    f = PoliteFetcher(sc["user_agent"], sc["request_delay_s"], cfg.data_dir / "raw")
    html = f.get(sc["discover_url"], save_as="discover_dump.html")
    m = CAMPAIGN_HREF_RE.search(html)
    if m:
        f.get(sc["campaign_url_template"].format(id=m.group(1)), save_as="campaign_dump.html")
    typer.echo(f"Saved to {cfg.data_dir / 'raw'} (discover_dump.html, campaign_dump.html)")


@scout_app.command("report")
def scout_report(config: str = CFG):
    """Print the latest Scout report."""
    cfg = load_config(config)
    p = cfg.data_dir / "scout_report_latest.json"
    if not p.exists():
        raise typer.Exit("No report yet. Run `clipper scout run`.")
    _print_scout(json.loads(p.read_text(encoding="utf-8")))


def _print_scout(rep: dict):
    typer.echo(f"\n{rep.get('campaigns', 0)} campaigns parsed ({rep.get('strategy')}), {rep.get('passed', 0)} passed.\n")
    ranked = [r for r in rep.get("ranked", []) if r["passed"]][:10]
    if ranked:
        typer.echo(f"{'opp':>6}  {'$/1K':>5}  {'left $':>8}  {'days':>5}  {'comp':>5}  {'vods':>4}  title")
        for r in ranked:
            fmt = lambda v, f: (f.format(v) if v is not None else "-")  # noqa: E731
            typer.echo(f"{r['opportunity']:>6.3f}  {fmt(r['rate_per_1k'], '{:.2f}'):>5}  "
                       f"{fmt(r['remaining_usd'], '{:,.0f}'):>8}  {fmt(r['days_left'], '{:.1f}'):>5}  "
                       f"{fmt(r['competition_per_100usd'], '{:.1f}'):>5}  {fmt(r['supply_vods'], '{}'):>4}  "
                       f"{(r['title'] or '')[:50]}")
    rec = rep.get("recommendation")
    if rec:
        typer.echo("\nRecommendation:\n" + json.dumps(rec, indent=2))
    if rep.get("report_path"):
        typer.echo(f"\nFull report: {rep['report_path']}")


# ---------------------------------------------------------------------------------------- prepare

@app.command()
def prepare(campaign_id: str,
            config: str = CFG):
    """Agent 2: deep-read a campaign brief, discover VOD sources, output ingest commands."""
    from .preparer.run import run_preparer
    cfg = load_config(config)
    out = run_preparer(cfg, campaign_id)
    _print_preparer(out)


def _print_preparer(out: dict):
    typer.echo(f"\nCampaign : {out.get('campaign_title') or out['campaign_id']}")
    typer.echo(f"URL      : {out['campaign_url']}")

    ch = out.get("channels", {})
    if ch.get("twitch"):
        typer.echo(f"Twitch   : {', '.join(ch['twitch'])}")
    if ch.get("youtube"):
        typer.echo(f"YouTube  : {', '.join(ch['youtube'])}")
    if ch.get("kick"):
        typer.echo(f"Kick     : {', '.join(ch['kick'])}")

    req = out.get("requirements", {})
    dur = req.get("clip_duration", {})
    if dur.get("min_s") or dur.get("max_s"):
        typer.echo(f"Duration : {dur.get('min_s', '?')}s – {dur.get('max_s', '?')}s")
    if req.get("min_views"):
        typer.echo(f"Min views: {req['min_views']:,.0f}")
    if req.get("restrictions"):
        typer.echo("\nRequirements/restrictions:")
        for r in req["restrictions"][:5]:
            typer.echo(f"  • {r.strip()[:120]}")

    sources = out.get("sources", [])
    if sources:
        typer.echo(f"\nTop sources ({len(sources)} found):")
        for s in sources[:8]:
            note = f"  [{s.get('note', '')}]" if s.get("note") else ""
            if s["platform"] == "twitch":
                typer.echo(f"  [{s['platform']}] {s['channel']} | {s.get('title','')[:50]} "
                           f"| {s.get('duration_h', '?')}h | {s.get('published_at','')[:10]}{note}")
            else:
                typer.echo(f"  [{s['platform']}] {s['channel']} | {s['url']}{note}")

    cmds = out.get("auto_commands") or out.get("ingest_commands", [])
    if cmds:
        typer.echo("\nReady to run (newest first):")
        for cmd in cmds[:5]:
            typer.echo(f"  {cmd}")

    manual = out.get("manual_additions", {})
    if manual.get("drive_links"):
        typer.echo("\nDrive links (noted, not fetched):")
        for dl in manual["drive_links"]:
            typer.echo(f"  {dl}")

    if out.get("brief_path"):
        typer.echo(f"\nFull brief: {out['brief_path']}")


# ------------------------------------------------------------------------------------------ ingest

@ingest_app.command("twitch")
def ingest_twitch(vod_id: str, config: str = CFG):
    """Download a Twitch VOD + chat and rank highlight windows."""
    from .ingest.run import run_ingest
    out = run_ingest(load_config(config), vod_id=vod_id)
    _print_candidates(out)


@ingest_app.command("local")
def ingest_local(video: Path, chat: Optional[Path] = typer.Option(None, help="Chat JSON (Twitch or yt-dlp live_chat)"),
                 vod_id: Optional[str] = typer.Option(None, help="Twitch VOD id, enables community-clip signal"),
                 config: str = CFG):
    """Rank highlight windows in a video already on disk (YouTube/Kick VODs, or re-runs)."""
    from .ingest.run import run_ingest
    out = run_ingest(load_config(config), vod_id=vod_id, video=video, chat_file=chat, skip_download=True)
    _print_candidates(out)


@ingest_app.command("preview")
def ingest_preview(key: str, rank: int, config: str = CFG):
    """Cut candidate #RANK from VOD KEY to an mp4 for a quick look."""
    from .ingest.run import cut_preview
    cut_preview(load_config(config), key, rank)


def _print_candidates(out: dict):
    typer.echo(f"\n{out['vod']}: {out['duration_s'] / 3600:.2f} h, signals = {', '.join(out['signals'])}\n")
    typer.echo(f"{'#':>3}  {'start':>8}  {'len':>4}  {'score':>6}  top features")
    for c in out["candidates"]:
        top = sorted(c["features"].items(), key=lambda kv: kv[1], reverse=True)[:3]
        h, m, s = int(c["start_s"] // 3600), int(c["start_s"] % 3600 // 60), int(c["start_s"] % 60)
        typer.echo(f"{c['rank']:>3}  {h:d}:{m:02d}:{s:02d}  {int(c['end_s'] - c['start_s']):>4}  "
                   f"{c['score']:>6.2f}  " + ", ".join(f"{k}={v:+.1f}" for k, v in top))
    typer.echo(f"\nSaved: {out['path']}")


@ingest_app.command("url")
def ingest_url(url: str, config: str = CFG):
    """YouTube / Kick / any yt-dlp URL: download (with YouTube live-chat replay) and rank highlight windows."""
    from .ingest.download import download_url
    from .ingest.run import run_ingest
    cfg = load_config(config)
    d = download_url(url, cfg.data_dir / "vods")
    out = run_ingest(cfg, video=d["video"], chat_file=d["chat"], skip_download=True,
                     meta={k: d[k] for k in ("channel", "title", "platform", "url")})
    _print_candidates(out)


# ------------------------------------------------------------------------------------------ editor

def _ranks(spec: str) -> list[int]:
    out: list[int] = []
    for part in spec.split(","):
        a, _, b = part.partition("-")
        out += list(range(int(a), int(b) + 1)) if b else [int(a)]
    return out


@app.command()
def edit(key: str, ranks: str = typer.Argument("1-5", help="e.g. 1-5 or 1,3,7"),
         layout: Optional[str] = typer.Option(None, help="blur | blur_zoom | split (default: rotate)"),
         hook: Optional[str] = typer.Option(None, help="Override the on-screen hook text"),
         config: str = CFG):
    """Agent 3: render candidates as captioned 9:16 clips into data/out/ (the review queue)."""
    from .editor.run import edit as run_edit
    run_edit(load_config(config), key, _ranks(ranks), layout=layout, hook=hook)


@app.command()
def auto(source: Optional[str] = typer.Argument(None, help="Twitch VOD id (digits) or any URL"),
         campaign: Optional[str] = typer.Option(None, "--campaign", help="Run preparer first, then ingest top source"),
         top: int = typer.Option(5, help="How many top candidates to render"),
         config: str = CFG):
    """Ingest + edit in one go.  SOURCE = Twitch VOD id or URL.
    Use --campaign <id> to let the Preparer discover the best VOD automatically."""
    from .editor.run import edit as run_edit
    from .ingest.download import download_url
    from .ingest.run import run_ingest
    cfg = load_config(config)

    if campaign and not source:
        from .preparer.run import run_preparer
        prep = run_preparer(cfg, campaign, manual_inputs=[])  # non-interactive; no gate
        _print_preparer(prep)
        cmds = prep.get("auto_commands") or []
        if not cmds:
            raise typer.Exit("[preparer] No actionable sources found. "
                             "Check the brief or supply a VOD URL manually.")
        # Use the top-ranked source (first auto_cmd → extract the VOD id or URL)
        top_source = prep["sources"][0]
        if top_source["platform"] == "twitch":
            source = top_source["vod_id"]
        else:
            source = top_source["url"]
        typer.echo(f"\n[auto] using top source: {source}\n")

    if not source:
        raise typer.Exit("Provide a SOURCE argument or --campaign <id>.")

    if source.isdigit():
        out = run_ingest(cfg, vod_id=source, meta={"platform": "twitch"})
    else:
        d = download_url(source, cfg.data_dir / "vods")
        out = run_ingest(cfg, video=d["video"], chat_file=d["chat"], skip_download=True,
                         meta={k: d[k] for k in ("channel", "title", "platform", "url")})
    _print_candidates(out)
    run_edit(cfg, out["vod"], list(range(1, min(top, len(out["candidates"])) + 1)))
    typer.echo("\nReview: clipper queue")


# ------------------------------------------------------------------------------------ review + log

@app.command()
def queue(config: str = CFG, all: bool = typer.Option(False, "--all", help="Include posted/rejected")):
    """List rendered clips waiting for review/posting."""
    from . import db
    cfg = load_config(config)
    conn = db.connect(cfg.data_dir)
    rows = conn.execute("SELECT * FROM clips " + ("" if all else "WHERE status='review' ") +
                        "ORDER BY created DESC").fetchall()
    if not rows:
        typer.echo("Queue empty.")
    for r in rows:
        typer.echo(f"[{r['status']:>8}] {r['clip_id']}  ({r['layout']}, {r['caption_style']})\n"
                   f"           file: {r['file']}\n           text: {r['post_text']}"
                   + (f"\n           url:  {r['tiktok_url']}  views 24h={r['views_24h']} 72h={r['views_72h']}"
                      if r["tiktok_url"] else ""))


@app.command()
def posted(clip_id: str, tiktok_url: str, campaign: Optional[str] = typer.Option(None, help="Campaign id/name"),
           config: str = CFG):
    """Mark a clip as posted (after you upload it to TikTok and submit it to the campaign)."""
    from . import db
    conn = db.connect(load_config(config).data_dir)
    n = conn.execute("UPDATE clips SET status='posted', tiktok_url=?, campaign_id=?, posted_at=? WHERE clip_id=?",
                     (tiktok_url, campaign, db.utcnow(), clip_id)).rowcount
    conn.commit()
    typer.echo("Logged." if n else f"No clip {clip_id}.")


@app.command("open")
def open_folder(clip_id: Optional[str] = typer.Argument(None, help="Clip id; omit to open data/out"),
                config: str = CFG):
    """Open a clip's folder in Windows Explorer (works from WSL) or your file manager."""
    import os
    import platform
    out = load_config(config).data_dir / "out"
    target = out / clip_id if clip_id else out
    target.mkdir(parents=True, exist_ok=True)
    if "microsoft" in platform.uname().release.lower() and shutil.which("explorer.exe"):
        win = subprocess.run(["wslpath", "-w", str(target)], capture_output=True, text=True).stdout.strip()
        subprocess.run(["explorer.exe", win])        # explorer.exe exits 1 even on success
    elif os.name == "nt":
        os.startfile(str(target))  # type: ignore[attr-defined]
    elif shutil.which("xdg-open"):
        subprocess.run(["xdg-open", str(target)])
    typer.echo(str(target))


@app.command()
def reject(clip_id: str, config: str = CFG):
    """Drop a clip from the queue."""
    from . import db
    conn = db.connect(load_config(config).data_dir)
    conn.execute("UPDATE clips SET status='rejected' WHERE clip_id=?", (clip_id,))
    conn.commit()


@app.command()
def views(clip_id: str, count: int, at: str = typer.Option("24h", help="24h or 72h"), config: str = CFG):
    """Record a clip's TikTok views at 24 h or 72 h."""
    from . import db
    col = {"24h": "views_24h", "72h": "views_72h"}[at]
    conn = db.connect(load_config(config).data_dir)
    conn.execute(f"UPDATE clips SET {col}=? WHERE clip_id=?", (count, clip_id))
    conn.commit()


if __name__ == "__main__":
    app()
