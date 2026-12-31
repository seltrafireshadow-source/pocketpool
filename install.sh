#!/usr/bin/env bash
# ============================================================
#  LarpCode Web (OpenCode Free) — one-time setup for Termux
#  Pasang Python + wgcf + wireproxy (WARP) sekali saja.
#  Jalankan:  bash install.sh
# ============================================================
set -e
cd "$(dirname "$0")"

echo "[1/4] Python ..."
if command -v python3 >/dev/null 2>&1; then
  echo "      OK: $(python3 --version 2>&1)"
elif command -v python >/dev/null 2>&1; then
  echo "      OK: $(python --version 2>&1)"
else
  echo "      Installing python ..."
  pkg update -y
  pkg install -y python
fi
PY=python3; command -v python3 >/dev/null 2>&1 || PY=python

command -v curl >/dev/null 2>&1 || pkg install -y curl
mkdir -p "$HOME/.local/bin"
ARCH="$(uname -m)"
case "$ARCH" in
  aarch64|arm64) SUFFIX="arm64" ;;
  x86_64|amd64)  SUFFIX="amd64" ;;
  *)             SUFFIX="arm64" ;;
esac

echo "[2/4] wgcf (registrasi identitas Cloudflare WARP) ..."
if command -v wgcf >/dev/null 2>&1; then
  echo "      OK: $(wgcf --version 2>&1 | head -1)"
else
  # resolusi versi terbaru dari GitHub API (fallback: 2.3.1)
  VER=$(curl -s https://api.github.com/repos/ViRb3/wgcf/releases/latest \
        | "$PY" -c "import sys,json;print(json.load(sys.stdin)['tag_name'].lstrip('v'))" 2>/dev/null || echo "2.3.1")
  URL="https://github.com/ViRb3/wgcf/releases/latest/download/wgcf_${VER}_linux_${SUFFIX}"
  echo "      Downloading wgcf ${VER} (linux_${SUFFIX}) ..."
  curl -L -o "$HOME/.local/bin/wgcf" "$URL"
  chmod +x "$HOME/.local/bin/wgcf"
  echo "      wgcf -> ~/.local/bin/wgcf"
fi

echo "[3/4] wireproxy (tunnel WARP -> HTTP proxy lokal) ..."
if command -v wireproxy >/dev/null 2>&1; then
  echo "      OK: wireproxy sudah ada"
else
  URL="https://github.com/windtf/wireproxy/releases/latest/download/wireproxy_linux_${SUFFIX}.tar.gz"
  echo "      Downloading wireproxy (linux_${SUFFIX}) ..."
  curl -L -o /tmp/wireproxy.tar.gz "$URL"
  mkdir -p /tmp/wp_extract
  tar -xzf /tmp/wireproxy.tar.gz -C /tmp/wp_extract
  BIN=$(find /tmp/wp_extract -name wireproxy -type f | head -1)
  [ -n "$BIN" ] && mv "$BIN" "$HOME/.local/bin/wireproxy"
  chmod +x "$HOME/.local/bin/wireproxy"
  echo "      wireproxy -> ~/.local/bin/wireproxy"
fi

echo "[4/4] Membuat skrip executable ..."
chmod +x start.sh server.py 2>/dev/null || true

echo ""
echo "============================================================"
echo "  Setup selesai. Jalankan server:"
echo "      bash start.sh"
echo "  Lalu buka browser:  http://localhost:8080"
echo "============================================================"
