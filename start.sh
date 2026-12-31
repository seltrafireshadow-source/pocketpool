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
  echo "[error] Python tidak ditemukan. Jalankan dulu:  bash install.sh"
  exit 1
fi

# Pastikan ~/.local/bin (wgcf) ada di PATH kalau ada
[ -d "$HOME/.local/bin" ] && export PATH="$HOME/.local/bin:$PATH"

command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock
exec "$PY" server.py "$@"
