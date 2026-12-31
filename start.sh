#!/usr/bin/env bash
# ============================================================
#  LarpCode Web (OpenCode Free) — jalankan server
#  Jalankan:  bash start.sh
#  Lalu buka: http://localhost:8080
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

exec "$PY" server.py "$@"
