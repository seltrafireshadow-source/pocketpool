#!/usr/bin/env bash
# ============================================================
#  PocketPool — one-time setup for Termux
#  Installs Python + wgcf + wireproxy (WARP) once.
#  Run:  bash install.sh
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
command -v git >/dev/null 2>&1 || pkg install -y git
command -v proot >/dev/null 2>&1 || pkg install -y proot
# procps gives pgrep/pkill (optional: tunnel reuse still works by probing the port)
command -v pgrep >/dev/null 2>&1 || pkg install -y procps 2>/dev/null || true
[ -f "$PREFIX/etc/tls/cert.pem" ] || pkg install -y ca-certificates
# libc++ is required by the curl-impersonate Android binary (otherwise: CANNOT LINK EXECUTABLE)
command -v libc++_shared.so >/dev/null 2>&1 || { [ -f "$PREFIX/lib/libc++_shared.so" ] || pkg install -y libc++; }
mkdir -p "$HOME/.local/bin"
if ! command -v curl-impersonate >/dev/null 2>&1; then
  echo "Downloading curl-impersonate (Android aarch64, browser TLS fingerprint) ..."
  curl -L -o ci.tar.gz "https://github.com/lexiforest/curl-impersonate/releases/latest/download/curl-impersonate-v2.5.0.aarch64-linux-android.tar.gz" \
    && mkdir -p ci_extract \
    && tar -xzf ci.tar.gz -C ci_extract \
    && cp ci_extract/curl-impersonate "$HOME/.local/bin/curl-impersonate" \
    && cp ci_extract/curl_chrome151 "$HOME/.local/bin/curl_chrome151" \
    && cp ci_extract/curl_safari260 "$HOME/.local/bin/curl_safari260" \
    && chmod +x "$HOME/.local/bin/curl-impersonate" "$HOME/.local/bin/curl_chrome151" "$HOME/.local/bin/curl_safari260" \
    && rm -rf ci.tar.gz ci_extract \
    || echo "      (curl-impersonate download failed; continuing with plain curl)"
fi
ARCH="$(uname -m)"
case "$ARCH" in
  aarch64|arm64) SUFFIX="arm64" ;;
  x86_64|amd64)  SUFFIX="amd64" ;;
  *)             SUFFIX="arm64" ;;
esac

echo "[2/4] wgcf (Cloudflare WARP identity registration) ..."
if command -v wgcf >/dev/null 2>&1; then
  echo "      OK: $(wgcf --version 2>&1 | head -1)"
else
  # resolve the latest version from the GitHub API (fallback: 2.3.1)
  VER=$(curl -s https://api.github.com/repos/ViRb3/wgcf/releases/latest \
        | "$PY" -c "import sys,json;print(json.load(sys.stdin)['tag_name'].lstrip('v'))" 2>/dev/null || echo "2.3.1")
  URL="https://github.com/ViRb3/wgcf/releases/latest/download/wgcf_${VER}_linux_${SUFFIX}"
  echo "      Downloading wgcf ${VER} (linux_${SUFFIX}) ..."
  curl -L -o "$HOME/.local/bin/wgcf" "$URL"
  chmod +x "$HOME/.local/bin/wgcf"
  echo "      wgcf -> ~/.local/bin/wgcf"
fi

echo "[3/4] wireproxy (WARP tunnel -> local HTTP proxy) ..."
if command -v wireproxy >/dev/null 2>&1; then
  echo "      OK: wireproxy already installed"
else
  URL="https://github.com/windtf/wireproxy/releases/latest/download/wireproxy_linux_${SUFFIX}.tar.gz"
  echo "      Downloading wireproxy (linux_${SUFFIX}) ..."
  curl -L -o wireproxy.tar.gz "$URL"
  mkdir -p wp_extract
  tar -xzf wireproxy.tar.gz -C wp_extract
  BIN=$(find wp_extract -name wireproxy -type f | head -1)
  [ -n "$BIN" ] && mv "$BIN" "$HOME/.local/bin/wireproxy"
  chmod +x "$HOME/.local/bin/wireproxy"
  rm -rf wireproxy.tar.gz wp_extract
  echo "      wireproxy -> ~/.local/bin/wireproxy"
fi

echo "[4/4] Making scripts executable ..."
chmod +x start.sh server.py 2>/dev/null || true

echo ""
echo "============================================================"
echo "  Setup done. Run the server:"
echo "      bash start.sh"
echo "  Then open browser:  http://localhost:8080"
echo "============================================================"
