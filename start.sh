#!/usr/bin/env bash
# ============================================================
#  PocketPool — run the server
#  Run:  bash start.sh
#  Then open: http://localhost:8080
# ============================================================
cd "$(dirname "$0")"

if command -v python3 >/dev/null 2>&1; then
  PY=python3
elif command -v python >/dev/null 2>&1; then
  PY=python
else
  echo "[error] Python not found. Run this first:  bash install.sh"
  exit 1
fi

# Make sure ~/.local/bin (wgcf, curl_chrome151) is on PATH when present
[ -d "$HOME/.local/bin" ] && export PATH="$HOME/.local/bin:$PATH"

# Keep the CPU awake so the tunnel and server stay alive while the screen is off
command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock

exec "$PY" server.py "$@"
