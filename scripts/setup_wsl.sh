#!/usr/bin/env bash
# One-shot setup for clipper on Ubuntu (WSL2 or native). Safe to re-run.
# Usage (from the repo folder):  bash scripts/setup_wsl.sh
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$(pwd)"

say() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }

case "$ROOT" in
  /mnt/*) echo "!! This folder is on a Windows drive ($ROOT). Disk I/O there is slow from WSL."
          echo "   Move it first:  cp -r \"$ROOT\" ~/clipper && cd ~/clipper && bash scripts/setup_wsl.sh"
          exit 1 ;;
esac

say "System packages (sudo password needed once)"
sudo apt-get update -y
sudo apt-get install -y python3 python3-venv python3-pip ffmpeg fontconfig unzip curl ca-certificates jq
ICU_PKG="$(apt-cache search --names-only '^libicu[0-9]+$' | awk '{print $1}' | sort -V | tail -1)"
[ -n "$ICU_PKG" ] && sudo apt-get install -y "$ICU_PKG" || true      # .NET runtime dependency of TwitchDownloaderCLI

say "Caption fonts (Arial Black, Impact, Verdana)"
if ! fc-list : family | grep -qi "arial black"; then
  echo "ttf-mscorefonts-installer msttcorefonts/accepted-mscorefonts-eula select true" | sudo debconf-set-selections
  sudo apt-get install -y software-properties-common >/dev/null
  sudo add-apt-repository -y multiverse >/dev/null 2>&1 || true
  sudo apt-get update -y >/dev/null
  sudo apt-get install -y ttf-mscorefonts-installer || echo "!! font install failed; captions will fall back to DejaVu Sans"
  fc-cache -f >/dev/null
fi

say "Deno (yt-dlp needs a JavaScript runtime for YouTube)"
if ! command -v deno >/dev/null && [ ! -x "$HOME/.deno/bin/deno" ]; then
  curl -fsSL https://deno.land/install.sh | sh -s -- -y
fi
grep -q '.deno/bin' "$HOME/.bashrc" || echo 'export PATH="$HOME/.deno/bin:$PATH"' >> "$HOME/.bashrc"
export PATH="$HOME/.deno/bin:$PATH"

say "TwitchDownloaderCLI (Linux x64) -> bin/"
mkdir -p bin
if [ ! -x bin/TwitchDownloaderCLI ]; then
  URL="$(curl -fsSL https://api.github.com/repos/lay295/TwitchDownloader/releases/latest \
        | jq -r '.assets[].browser_download_url | select(test("CLI.*Linux-x64\\.zip$"))' | head -1)"
  if [ -n "$URL" ]; then
    curl -fsSL "$URL" -o /tmp/tdcli.zip
    unzip -o -q /tmp/tdcli.zip -d bin/
    chmod +x bin/TwitchDownloaderCLI
  else
    echo "!! Couldn't find the Linux CLI asset. Download it by hand from"
    echo "   https://github.com/lay295/TwitchDownloader/releases into $ROOT/bin/ and chmod +x it."
  fi
fi

say "Python environment"
[ -d .venv ] || python3 -m venv .venv
# shellcheck disable=SC1091
source .venv/bin/activate
pip install -q --upgrade pip
pip install -q -e ".[dev]"
[ -f .env ] || cp .env.example .env

say "Checks"
clipper doctor
pytest -q

cat <<'EOF'

Setup done. Every new terminal:
    cd ~/clipper && source .venv/bin/activate
Then try:
    clipper scout dump && clipper scout run --no-llm
EOF
