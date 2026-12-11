"""Config loading: config.yaml for thresholds, .env for secrets."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv


class Config:
    def __init__(self, raw: dict[str, Any], root: Path):
        self.raw = raw
        self.root = root

    def __getitem__(self, key: str) -> Any:
        return self.raw[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.raw.get(key, default)

    @property
    def data_dir(self) -> Path:
        p = self.root / self.raw.get("data_dir", "data")
        p.mkdir(parents=True, exist_ok=True)
        return p

    def tool(self, name: str) -> str:
        """Resolve a tool from config: on PATH, or a path relative to the repo root (e.g. bin/TwitchDownloaderCLI)."""
        import shutil
        p = Path(name).expanduser()
        if len(p.parts) == 1 and shutil.which(name):      # bare name on PATH
            return shutil.which(name)
        if not p.is_absolute():
            p = self.root / p
        for cand in (p, p.with_suffix(".exe")):
            if cand.exists():
                return str(cand)
        return name

    @staticmethod
    def secret(name: str, required: bool = False) -> str | None:
        val = os.environ.get(name) or None
        if required and not val:
            raise RuntimeError(f"Missing {name}. Add it to your .env file (see .env.example).")
        return val


def load_config(path: str | Path = "config.yaml") -> Config:
    path = Path(path).resolve()
    root = path.parent
    load_dotenv(root / ".env")
    # yt-dlp needs a JS runtime (Deno) for YouTube; the installer puts it in ~/.deno/bin
    deno = Path.home() / ".deno" / "bin"
    if deno.exists() and str(deno) not in os.environ.get("PATH", ""):
        os.environ["PATH"] = str(deno) + os.pathsep + os.environ.get("PATH", "")
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    return Config(raw, root)
