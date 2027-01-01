#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PocketPool — OpenCode Free
==========================
A single-file web server for Termux. Uses the OpenCode Free provider.

Features: API key management, OpenAI-compatible API, and network routing
(WARP/Tor) for stable connections.

Run:  python server.py   (or:  bash start.sh)
Dashboard: http://localhost:8080
"""

import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urlparse, parse_qs

VERSION = "1.3.0"
BRAND = "PocketPool"  # fixed brand, never changed by the user
BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "config.json"
STATE_FILE = BASE_DIR / "egress-state.json"
DEBUG_FILE = BASE_DIR / "debug.log"

# --------------------------------------------------------------------------
# Default configuration — OpenCode Free ONLY
# --------------------------------------------------------------------------
DEFAULT_CONFIG = {
    "settings": {
        "host": "0.0.0.0",
        "port": 8080,
        "defaultProvider": "OpenCode Free",
        "displayName": "",
        "autoUpdate": True,
    },
    "providers": [
        {
            "name": "OpenCode Free",
            "baseUrl": "https://opencode.ai/inference/openai/v1",
            "apiKey": "",  # free models need no API key
            "models": ["big-pickle", "deepseek-v4.1-flash-free", "muse-ember-1.1-free"],
            "isDefault": True,
            "timeout": 120,
        },
        {
            "name": "Kilo Free",
            "baseUrl": "https://api.kilo.ai/api/gateway",
            "apiKey": "",  # keyless free pool, separate from the shared OpenCode pool
            "models": ["kilo-auto/free"],
            "isDefault": False,
            "fallback": True,
            "timeout": 120,
        },
    ],
    "tokens": [],
    "egress": {
        "backend": "warp",            # warp | external | tor | none
        "warpProtocol": "wireguard",
        "autoRotate": True,           # auto-rotate on limit
        "rotateMode": "auto",          # auto | manual
        "resumeAfterRotation": True,  # retry request after rotate
        "maxRotationsPerHour": 30,
        "wgcfBin": "wgcf",
        "wireproxyBin": "wireproxy",
        "torBin": "tor",
        "externalServerUrl": "",
        "dataDir": "",                # default ~/.local/share/pocketpool/egress
    },
}


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


BRAND_HOST = "localhost"   # short and always resolves on Android


def local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def gen_token():
    return "tal_" + secrets.token_urlsafe(24)


_transport_override = None
_force_ipv6 = True
_header_profile = "opencode"
_curl_bin_cache = []
_curl_env_cache = []


def _curl_env():
    """LD_LIBRARY_PATH with Termux libdir so curl-impersonate finds libc++_shared.so."""
    if _curl_env_cache:
        return _curl_env_cache[0]
    env = None
    for cand in (os.environ.get("PREFIX", ""), "/data/data/com.termux/files/usr", "/usr/local/lib", "/usr/lib"):
        lib = os.path.join(cand, "lib") if cand else ""
        if lib and os.path.isdir(lib):
            env = os.environ.copy()
            env["LD_LIBRARY_PATH"] = lib + (":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
            break
    _curl_env_cache.append(env)
    return env


def _curl_bin():
    """Prefer the real curl-impersonate binary (browser TLS fingerprint) if installed."""
    if _transport_override:
        return _transport_override
    if _curl_bin_cache:
        return _curl_bin_cache[0]
    for n in ("curl-impersonate", "curl_chrome151", "curl-impersonate-chrome", "curl"):
        p = resolve_bin(n)
        if p:
            _curl_bin_cache.append(p)
            dlog("provider", f"transport binary: {p}")
            return p
    _curl_bin_cache.append("curl")
    dlog("provider", "transport binary: curl")
    return "curl"


def _ca_bundle():
    """CA bundle for BoringSSL-based curl-impersonate (Termux keeps it under $PREFIX)."""
    cands = [
        os.path.join(os.environ.get("PREFIX", ""), "etc", "tls", "cert.pem"),
        os.path.join(os.environ.get("PREFIX", ""), "etc", "ssl", "certs", "ca-certificates.crt"),
        "/data/data/com.termux/files/usr/etc/tls/cert.pem",
        "/etc/ssl/certs/ca-certificates.crt",
        "/etc/ssl/cert.pem",
    ]
    for c in cands:
        if c and os.path.exists(c):
            return c
    return ""


def _curl_prefix(binary=None):
    """Command prefix for the transport. Termux has no /bin/sh, so wrapper scripts
    (curl_chrome151) use the real binary beside them; BoringSSL needs --cacert."""
    b = binary or _curl_bin()
    base = os.path.basename(b).lower()
    imp = None
    if base.startswith("curl_chrome"):
        # wrapper script (shebang /bin/sh breaks on Termux): prefer the real binary beside it
        real = os.path.join(os.path.dirname(b), "curl-impersonate")
        if os.path.exists(real):
            imp = ["--impersonate", "chrome" + (base[len("curl_chrome"):] or "151")]
            b = real
        else:
            return ["sh", b]
    elif "impersonate" in base:
        imp = ["--impersonate", "chrome151"]
    if imp is not None:
        ca = _ca_bundle()
        # --impersonate makes curl advertise br/gzip/deflate, so --compressed is required
        return [b] + imp + ["--compressed"] + (["--cacert", ca] if ca else [])
    return [b]



def gen_id():
    return secrets.token_hex(6)


def resolve_bin(name):
    """Cari binary di PATH, fallback ke ~/.local/bin (Termux menaruh wgcf/wireproxy di situ)."""
    import shutil
    p = shutil.which(name)
    if p:
        return p
    cand = os.path.join(os.path.expanduser("~"), ".local", "bin", name)
    return cand if os.path.exists(cand) else None


def default_egress_state():
    return {
        "currentIdentity": "",
        "currentExitIp": "",
        "rotations": [],
        "burnedIps": [],
        "hourlyCount": 0,
        "hourlyWindowStart": now_iso(),
        "usage": {"requests": 0, "lastReset": now_iso()},
    }


_lock = threading.Lock()
_state_lock = threading.Lock()
_config = None
_egress_state = None
_started_at = datetime.now(timezone.utc)
_activity = []


def load_config():
    global _config
    with _lock:
        if _config is not None:
            return _config
        if CONFIG_FILE.exists():
            try:
                data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                cfg = dict(DEFAULT_CONFIG)
                cfg.update(data)
                cfg["settings"] = {**DEFAULT_CONFIG["settings"], **data.get("settings", {})}
                cfg["egress"] = {**DEFAULT_CONFIG["egress"], **data.get("egress", {})}
                # Providers added in newer versions (e.g. Kilo Free fallback) are appended once
                have = {p.get("name") for p in cfg.get("providers", [])}
                for dp in DEFAULT_CONFIG["providers"]:
                    if dp["name"] not in have:
                        cfg.setdefault("providers", []).append(dp)
                # Retired upstream models are dropped from the saved provider lists
                retired = {"beam-free"}
                for prov in cfg.get("providers", []):
                    models = prov.get("models") or []
                    kept = [m for m in models if m not in retired]
                    if kept != models:
                        prov["models"] = kept
                # muse-ember-1.1-free is part of the default 4-model set; add it once to older configs
                for prov in cfg.get("providers", []):
                    if prov.get("name") == "OpenCode Free":
                        models = prov.get("models") or []
                        if "muse-ember-1.1-free" not in models and "beam-free" not in models:
                            prov["models"] = models + ["muse-ember-1.1-free"]
                _config = cfg
                return _config
            except Exception as e:
                print(f"[warn] config.json unreadable, using defaults: {e}", file=sys.stderr)
        _config = json.loads(json.dumps(DEFAULT_CONFIG))
        save_config()
        return _config


def save_config():
    tmp = CONFIG_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(_config, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(CONFIG_FILE)


def load_egress_state():
    global _egress_state
    with _state_lock:
        if _egress_state is not None:
            return _egress_state
        if STATE_FILE.exists():
            try:
                _egress_state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
                return _egress_state
            except Exception:
                pass
        _egress_state = default_egress_state()
        save_egress_state()
        return _egress_state


_save_lock = threading.Lock()


def save_egress_state():
    """Atomic write with a unique temp name: concurrent requests never share a .tmp file."""
    with _save_lock:
        data = json.dumps(_egress_state, indent=2, ensure_ascii=False)
        fd, tmp = tempfile.mkstemp(dir=str(STATE_FILE.parent), prefix="egress-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(data)
            os.replace(tmp, STATE_FILE)
        except Exception:
            try:
                os.unlink(tmp)
            except Exception:
                pass
            raise


def find_provider(cfg, name):
    for p in cfg["providers"]:
        if p.get("name") == name:
            return p
    return None


def fallback_provider(cfg, exclude=None):
    """Next keyless free pool to try when the primary pool refuses (provider.fallback)."""
    for p in cfg.get("providers", []):
        if p.get("fallback") and p is not exclude and p.get("name") != (exclude or {}).get("name"):
            return p
    return None


# provider name -> {"until": epoch, "identity": exit IP that was refused, "retryAfter": seconds}
# A free pool's quota is tracked per exit identity (IPv6 /64), like LarpCode does:
# a refusal from one exit address does not mean a fresh WARP exit address is spent too.
_pool_cooldown = {}


def _ip_identity(ip):
    """Canonical bucket for a public exit IP: IPv6 -> its /64 prefix, IPv4 -> exact."""
    ip = (ip or "").strip()
    if not ip:
        return ""
    if ":" in ip:
        return ":".join(ip.split(":")[:4])
    return ip


_pool_cooldown_loaded = False


def _ensure_pool_cooldown():
    global _pool_cooldown_loaded
    if not _pool_cooldown_loaded:
        _pool_cooldown_loaded = True
        _load_pool_cooldown()


def _pool_available(name):
    _ensure_pool_cooldown()
    ent = _pool_cooldown.get(name)
    if not ent:
        return True
    until = ent.get("until", 0) if isinstance(ent, dict) else float(ent or 0)
    if time.time() >= until:
        return True
    # A different exit identity is a fresh quota bucket for this pool (quota is per
    # exit IP / /64, not global): stop holding the cooldown for the old address.
    if isinstance(ent, dict):
        was = ent.get("identity", "")
        try:
            now = _ip_identity(load_egress_state().get("currentExitIp") or "")
        except Exception:
            now = ""
        if was and now and was != now:
            return True
    return False


def _pool_cooldown_left(name):
    """Seconds left on a pool cooldown that still applies to the current exit, else 0."""
    if _pool_available(name):
        return 0
    return max(0, int(_pool_cooldown_until(name) - time.time()))


def _pool_cooldown_until(name):
    ent = _pool_cooldown.get(name)
    if isinstance(ent, dict):
        return ent.get("until", 0)
    return float(ent or 0)


def _note_pool_cooldown(name, retry_after, from_probe=False):
    """Remember a pool refusal for retry-after seconds (min 60s) so we don't hammer it.
    from_probe=True (pool status cards / check.py) must never push the reset further out."""
    if from_probe and not _pool_available(name):
        return  # already cooling: a status probe does not extend the pool's own counter
    wait = int(retry_after or 0)
    if wait <= 0:
        wait = 60
    until = time.time() + wait
    if from_probe and isinstance(_pool_cooldown.get(name), dict):
        prev = _pool_cooldown[name].get("until", 0)
        if prev > until:
            return  # keep the earliest known end; never extend from a status probe
    ident = ""
    try:
        ident = _ip_identity(load_egress_state().get("currentExitIp") or "")
    except Exception:
        ident = ""
    _pool_cooldown[name] = {"until": until, "identity": ident, "retryAfter": wait}
    _save_pool_cooldown()
    dlog("pool", f"{name} refused; cooling down {wait}s (next try at {datetime.fromtimestamp(until, timezone.utc).strftime('%H:%M:%SZ')})", "WARN")


def _save_pool_cooldown():
    try:
        st = load_egress_state()
        st["poolCooldown"] = {k: dict(v) for k, v in _pool_cooldown.items() if isinstance(v, dict)}
        save_egress_state()
    except Exception as ex:
        dlog("pool", f"could not persist cooldown: {ex}", "WARN")


def _load_pool_cooldown():
    try:
        st = load_egress_state()
        saved = st.get("poolCooldown") or {}
        for k, v in saved.items():
            if isinstance(v, dict) and v.get("until"):
                _pool_cooldown.setdefault(k, {"until": float(v["until"]), "identity": v.get("identity", ""),
                                              "retryAfter": v.get("retryAfter", 0)})
    except Exception:
        pass


def active_provider(cfg):
    """Primary free pool unless it told us to wait (Retry-After); then the fallback pool."""
    p = default_provider(cfg)
    if not p:
        return None
    if p.get("fallback"):
        return p
    if _pool_available(p.get("name")):
        return p
    fb = fallback_provider(cfg, exclude=p)
    if fb:
        dlog("pool", f"primary {p.get('name')} still cooling down -> using {fb['name']} directly")
        return fb
    return p


def _fit_model(provider, body):
    """Make the request's model match the chosen pool (pools refuse foreign model names)."""
    want = body.get("model")
    models = provider.get("models") or []
    if want and (not models or want in models):
        return False
    if models:
        new = models[0]
        dlog("pool", f"model {want!r} not served by {provider.get('name')}; using {new!r}")
        body["model"] = new
        return True
    return False


def _provider_for_body(cfg, body):
    """Pick the provider from the requested model, else the currently active free pool.
    While the model's own pool is cooling down (Retry-After), go straight to the fallback pool."""
    want = body.get("model")
    if want:
        for p in cfg.get("providers", []):
            if want in (p.get("models") or []):
                if not p.get("fallback") and not _pool_available(p.get("name")):
                    fb = fallback_provider(cfg, exclude=p)
                    if fb:
                        dlog("pool", f"{p.get('name')} cooling down -> routing {want} to {fb['name']} directly")
                        return fb
                return p
    return active_provider(cfg)


def default_provider(cfg):
    name = cfg["settings"].get("defaultProvider")
    p = find_provider(cfg, name)
    if p:
        return p
    for p in cfg["providers"]:
        if p.get("isDefault"):
            return p
    return cfg["providers"][0] if cfg["providers"] else None


def log_activity(entry):
    _activity.append(entry)
    if len(_activity) > 200:
        del _activity[0: len(_activity) - 200]


_debug_mem = []
_debug_lock = threading.Lock()


def _log_safe(text):
    """One log line: strip control bytes so the log stays plain text (grep-friendly)."""
    out = []
    for ch in str(text):
        o = ord(ch)
        if ch == "\n" or ch == "\t":
            out.append(" ")
        elif ch == "\r":
            continue
        elif o < 32 or o == 127:
            out.append(" ")
        else:
            out.append(ch)
    return "".join(out)


def dlog(comp, msg, level="INFO"):
    """Detailed debug log -> debug.log + in-memory buffer (GET /api/debug)."""
    line = f"[{now_iso()}] [{level}] [{comp}] {_log_safe(msg)}"
    with _debug_lock:
        _debug_mem.append(line)
        if len(_debug_mem) > 500:
            del _debug_mem[:-500]
    try:
        with open(DEBUG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass
    return line


# --------------------------------------------------------------------------
# Egress engine / network routing
# --------------------------------------------------------------------------
def egress_data_dir(cfg):
    e = cfg["egress"]
    d = e.get("dataDir") or str(Path.home() / ".local/share/pocketpool/egress")
    p = Path(d)
    p.mkdir(parents=True, exist_ok=True)
    return p


def probe_exit_ip():
    try:
        req = urllib.request.Request("https://www.cloudflare.com/cdn-cgi/trace", headers={"User-Agent": "pocketpool"})
        body = urllib.request.urlopen(req, timeout=8).read().decode("utf-8", "replace")
        m = re.search(r"^ip=(.+)$", body, re.M)
        return m.group(1).strip() if m else ""
    except Exception:
        return ""


def burn_ip(ip, backend):
    if not ip:
        return
    st = load_egress_state()
    if ":" in ip:  # IPv6 /64 -> held until next UTC midnight + 65m
        now = datetime.now(timezone.utc)
        next_midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        exp = next_midnight + timedelta(minutes=65)
    else:  # IPv4 -> 24h
        exp = datetime.now(timezone.utc) + timedelta(hours=24)
    st["burnedIps"] = [b for b in st["burnedIps"] if not (b["ip"] == ip and b.get("expiresAt", "") >= now_iso())]
    st["burnedIps"].append({"ip": ip, "burnedAt": now_iso(), "expiresAt": exp.strftime("%Y-%m-%dT%H:%M:%SZ"), "backend": backend})
    if len(st["burnedIps"]) > 200:
        st["burnedIps"] = st["burnedIps"][-200:]
    save_egress_state()


def hourly_cap_ok(cfg):
    st = load_egress_state()
    cap = cfg["egress"].get("maxRotationsPerHour", 30)
    window_start = st.get("hourlyWindowStart") or now_iso()
    try:
        ws = datetime.strptime(window_start, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except Exception:
        ws = datetime.now(timezone.utc)
    if datetime.now(timezone.utc) - ws >= timedelta(hours=1):
        st["hourlyCount"] = 0
        st["hourlyWindowStart"] = now_iso()
        save_egress_state()
        return True
    return st.get("hourlyCount", 0) < cap


# --- wireproxy (WARP tunnel -> local HTTP proxy) ---
_wireproxy = {"proc": None, "proxy_url": "", "conf_path": "", "lastError": "", "adopted": False}
_wireproxy_lock = threading.Lock()
_rotate_lock = threading.Lock()
_last_rotate_at = 0.0


def _random_port():
    return 20000 + (int(secrets.token_hex(2), 16) % 20000)


def generate_wireproxy_conf(profile_text, http_port, socks_port):
    text = profile_text.rstrip()
    try:
        infos = socket.getaddrinfo("engage.cloudflareclient.com", 2408, 0, socket.SOCK_DGRAM)
        ipv4 = [i[4][0] for i in infos if i[0] == socket.AF_INET]
        host = ipv4[0] if ipv4 else infos[0][4][0]
        text, _n = re.subn(r"(?m)^(Endpoint\s*=\s*)[^\s:\]]+", r"\g<1>" + host, text, count=1)
        dlog("warp", f"pinned WARP endpoint to {host}")
    except Exception as ex:
        dlog("warp", f"endpoint resolve failed ({ex}); keeping hostname", "WARN")
    return (
        text
        + "\n\n[http]\nBindAddress = 127.0.0.1:%d\n\n[Socks5]\nBindAddress = 127.0.0.1:%d\n\n[Resolve]\nResolveStrategy = ipv6\n"
        % (http_port, socks_port)
    )


def stop_wireproxy():
    with _wireproxy_lock:
        p = _wireproxy.get("proc")
        if p:
            try:
                p.terminate()
                p.wait(timeout=5)
            except Exception:
                pass
        _wireproxy["proc"] = None
        _wireproxy["proxy_url"] = ""


def start_wireproxy(cfg, profile_text):
    res = {"ok": False, "error": "wireproxy failed"}
    for _attempt in range(3):
        res = _start_wireproxy_once(cfg, profile_text)
        if res.get("ok") and get_warp_proxy():
            return res
        dlog("wireproxy", f"attempt {_attempt + 1} failed (ok={res.get('ok')}); retrying", "WARN")
        time.sleep(1)
        kill_stale_wireproxy(cfg)
    return res


def _start_wireproxy_once(cfg, profile_text):
    """Run wireproxy with a wgcf profile -> local HTTP proxy (WARP exit IP)."""
    e = cfg["egress"]
    wireproxy_bin = resolve_bin(e.get("wireproxyBin") or "wireproxy")
    if not wireproxy_bin:
        return {"ok": False, "error": "wireproxy not found. Run: bash install.sh."}
    try:
        subprocess.run([wireproxy_bin, "--version"], capture_output=True, timeout=10)
    except FileNotFoundError:
        return {"ok": False, "error": f"'{wireproxy_bin}' not found. Run: bash install.sh."}
    except Exception as ex:
        return {"ok": False, "error": str(ex)}

    stop_wireproxy()
    data_dir = egress_data_dir(cfg)
    kill_stale_wireproxy(cfg)
    http_port = _free_port()
    socks_port = _free_port()
    conf_path = data_dir / "wireproxy.conf"
    conf_path.write_text(generate_wireproxy_conf(profile_text, http_port, socks_port), encoding="utf-8")
    # config test first (catches bad config before spawning)
    try:
        ct = subprocess.run(_maybe_proot(wireproxy_bin, ["-c", str(conf_path), "-n"]), capture_output=True, text=True, timeout=15)
        dlog("wireproxy", f"configtest rc={ct.returncode} out={((ct.stdout or '') + (ct.stderr or ''))[-300:]!r}")
        if ct.returncode != 0:
            msg = ((ct.stderr or ct.stdout or "wireproxy config invalid")[-300:]).strip()
            _wireproxy["lastError"] = msg
            return {"ok": False, "error": msg}
    except Exception as ex:
        dlog("wireproxy", f"configtest failed: {ex}", "WARN")
    log_path = data_dir / "wireproxy.log"
    try:
        lf = open(log_path, "w")
        proc = subprocess.Popen(_maybe_proot(wireproxy_bin, ["-c", str(conf_path)]), stdout=lf, stderr=lf)
        dlog("wireproxy", f"started bin={wireproxy_bin} pid={proc.pid} http=127.0.0.1:{http_port} conf={conf_path}")
    except Exception as ex:
        return {"ok": False, "error": str(ex)}

    proxy_url = f"http://127.0.0.1:{http_port}"
    _wireproxy["adopted"] = False
    with _wireproxy_lock:
        _wireproxy["proc"] = proc
        _wireproxy["proxy_url"] = proxy_url
        _wireproxy["conf_path"] = str(conf_path)

    # wait for tunnel ready: probe warp=on via proxy
    ready = False
    exit_ip = ""
    import time as _t
    for _attempt in range(20):
        _t.sleep(1)
        if proc.poll() is not None:
            dlog("wireproxy", f"exited early rc={proc.poll()} attempt={_attempt+1}", "ERROR")
            break
        try:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
            )
            req = urllib.request.Request("https://www.cloudflare.com/cdn-cgi/trace", headers={"User-Agent": "pocketpool"})
            body = opener.open(req, timeout=8).read().decode("utf-8", "replace")
            if "warp=on" in body:
                ready = True
                m = re.search(r"^ip=(.+)$", body, re.M)
                exit_ip = m.group(1).strip() if m else ""
                break
        except Exception:
            continue
    if not ready:
        try:
            tail = log_path.read_text(errors="replace").strip().splitlines()[-5:]
            _wireproxy["lastError"] = " | ".join(tail) if tail else "wireproxy produced no output"
        except Exception:
            _wireproxy["lastError"] = ""
    return {
        "ok": True, "proxy_url": proxy_url, "ready": ready, "exit_ip": exit_ip,
        "note": "wireproxy active (warp=on)." if ready else "wireproxy started (warp=on not yet verified).",
    }


def _proxy_port_alive(proxy_url):
    try:
        u = urlparse(proxy_url)
        host = u.hostname or "127.0.0.1"
        port = int(u.port or 80)
        with socket.create_connection((host, port), timeout=2):
            return True
    except Exception:
        return False


def get_warp_proxy():
    with _wireproxy_lock:
        url = _wireproxy.get("proxy_url") or ""
        if not url:
            return ""
        if _wireproxy.get("adopted"):
            # adopted from a previous run: trust it only while the port still answers
            if _proxy_port_alive(url):
                return url
            _wireproxy["adopted"] = False
            _wireproxy["proxy_url"] = ""
            dlog("warp", f"adopted tunnel {url} is gone; dropping it", "WARN")
            return ""
        p = _wireproxy.get("proc")
        if p and p.poll() is None:
            return url
    return ""


def _probe_pool(provider):
    """One tiny live request to see whether this free pool answers right now."""
    body = {"model": (provider.get("models") or ["x"])[0], "max_tokens": 8,
            "messages": [{"role": "user", "content": "Reply with: OK"}]}
    t0 = time.time()
    try:
        st, _ct, raw = call_provider(provider, body, timeout=25)
        ms = int((time.time() - t0) * 1000)
        txt = raw.decode("utf-8", "replace")
        if st == 200:
            try:
                j = json.loads(txt)
                ch = (j.get("choices") or [{}])[0].get("message") or {}
                reply = (ch.get("content") or ch.get("reasoning") or "").strip()[:60]
                resolved = j.get("model", "")
            except Exception:
                reply, resolved = "", ""
            return {"ok": True, "status": 200, "ms": ms, "reply": reply, "resolvedModel": resolved}
        ra = _last_retry_after
        return {"ok": False, "status": st, "ms": ms, "retryAfter": ra,
                "error": ("limit" if detect_limit_error(st, txt) else txt[:120])}
    except Exception as ex:
        return {"ok": False, "status": 0, "ms": int((time.time() - t0) * 1000), "error": str(ex)[:160]}


def pool_status(cfg):
    out = []
    for p in cfg.get("providers", []):
        name = p.get("name")
        cooling = not _pool_available(name)
        entry = {"name": name, "baseUrl": p.get("baseUrl"), "models": p.get("models", []),
                 "fallback": bool(p.get("fallback")), "usesWarp": bool(_provider_uses_warp(p)), "live": None,
                 "coolingDown": cooling,
                 "cooldownEndsAt": (datetime.fromtimestamp(_pool_cooldown_until(name), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                                    if cooling else ""),
                 "cooldownFromExit": ((_pool_cooldown.get(name) or {}).get("identity", "")
                                      if isinstance(_pool_cooldown.get(name), dict) else "")}
        if cooling:
            # do not send a live request while the pool is known to be cooling:
            # the provider restarts its Retry-After window on every attempt, so probing
            # would keep pushing the reset time further away. Show the remembered state.
            entry["live"] = {"ok": False, "status": 429, "retryAfter": max(0, int(_pool_cooldown_until(name) - time.time())),
                             "error": "limit", "cached": True, "recentExitIp": entry["cooldownFromExit"]}
        elif not p.get("fallback") or (cfg.get("settings", {}).get("poolProbe", True)):
            entry["live"] = _probe_pool(p)
            if entry["live"].get("status") == 429:
                _note_pool_cooldown(name, entry["live"].get("retryAfter"), from_probe=True)
        out.append(entry)
    return {"pools": out, "primary": (default_provider(cfg) or {}).get("name"),
            "fallback": (fallback_provider(cfg) or {}).get("name"), "checkedAt": now_iso()}


def build_diagnostics(cfg):
    st = load_egress_state()
    dd = egress_data_dir(cfg)

    def fstat(p):
        try:
            return {"exists": p.exists(), "size": (p.stat().st_size if p.exists() else 0)}
        except Exception:
            return {"exists": False, "size": 0}

    profile, conf, logp, acct = dd / "wgcf-profile.conf", dd / "wireproxy.conf", dd / "wireproxy.log", dd / "wgcf-account.toml"
    logtail = []
    try:
        if logp.exists():
            logtail = logp.read_text(errors="replace").strip().splitlines()[-10:]
    except Exception:
        pass
    proc = _wireproxy.get("proc")
    return {
        "backend": cfg["egress"].get("backend"), "mode": cfg["egress"].get("rotateMode"),
        "ip": probe_exit_ip(), "storedExitIp": st.get("currentExitIp"),
        "wgcf": resolve_bin(cfg["egress"].get("wgcfBin") or "wgcf"),
        "wireproxyBin": resolve_bin(cfg["egress"].get("wireproxyBin") or "wireproxy"),
        "wireproxyRunning": bool(get_warp_proxy()),
        "wireproxyPid": (proc.pid if proc else None),
        "wireproxyPoll": (proc.poll() if proc else None),
        "wireproxyProxy": _wireproxy.get("proxy_url", ""),
        "wireproxyError": _wireproxy.get("lastError", ""),
        "dataDir": str(dd), "profile": fstat(profile), "account": fstat(acct),
        "conf": fstat(conf), "wireproxyLogFile": fstat(logp), "wireproxyLogTail": logtail,
        "confFiles": [p.name for p in dd.glob("*.conf")] if dd.exists() else [],
        "egress": {"hourlyCount": st.get("hourlyCount"), "cap": cfg["egress"].get("maxRotationsPerHour"),
                   "burned": len(st.get("burnedIps", [])), "rotations": len(st.get("rotations", [])),
                   "requests": st.get("usage", {}).get("requests")},
    }


def ensure_dns():
    """Make sure Go binaries (wgcf) can resolve DNS on Termux.

    Termux' resolv.conf often points only to ::1, which Go's pure-Go resolver
    tries and fails (connection refused). Prepend public resolvers when missing.
    """
    prefix = os.environ.get("PREFIX", "")
    cands = []
    if prefix:
        cands.append(os.path.join(prefix, "etc", "resolv.conf"))
    cands.append("/etc/resolv.conf")
    target = None
    for c in cands:
        parent = os.path.dirname(c)
        if parent and os.path.isdir(parent):
            target = c
            break
    if not target:
        dlog("dns", "no resolv.conf location found", "WARN")
        return False
    try:
        cur = Path(target).read_text(encoding="utf-8") if os.path.exists(target) else ""
    except Exception:
        cur = ""
    if "1.1.1.1" in cur and "8.8.8.8" in cur:
        dlog("dns", f"{target} already has public resolvers")
        return True
    ok = False
    try:
        Path(target).write_text("nameserver 1.1.1.1\nnameserver 8.8.8.8\n" + cur, encoding="utf-8")
        dlog("dns", f"prepended 1.1.1.1/8.8.8.8 to {target}")
        ok = True
    except Exception as e:
        dlog("dns", f"could not write {target}: {e}", "WARN")
    etc = Path("/etc/resolv.conf")
    try:
        cur_etc = etc.read_text(encoding="utf-8") if etc.exists() else ""
        if "1.1.1.1" not in cur_etc:
            etc.write_text("nameserver 1.1.1.1\nnameserver 8.8.8.8\n" + cur_etc, encoding="utf-8")
            dlog("dns", f"wrote {etc}")
    except Exception as e2:
        dlog("dns", f"could not write /etc/resolv.conf: {e2}", "WARN")
    return ok


def _resolv_path():
    prefix = os.environ.get("PREFIX", "")
    if prefix:
        p = os.path.join(prefix, "etc", "resolv.conf")
        if os.path.exists(p):
            return p
    return "/etc/resolv.conf" if os.path.exists("/etc/resolv.conf") else None


def _maybe_proot(bin_path, args):
    """Run a Go binary under proot with a working resolv.conf bind (Termux has no /etc/resolv.conf)."""
    proot = resolve_bin("proot")
    resolv = _resolv_path()
    if proot and resolv:
        return [proot, "-b", f"{resolv}:/etc/resolv.conf", bin_path] + list(args)
    return [bin_path] + list(args)


def _ca_bundle():
    prefix = os.environ.get("PREFIX", "")
    cands = []
    if prefix:
        cands += [os.path.join(prefix, "etc", "tls", "cert.pem"),
                  os.path.join(prefix, "etc", "ssl", "cert.pem")]
    cands.append("/etc/ssl/certs/ca-certificates.crt")
    for c in cands:
        if os.path.exists(c):
            return c
    return None


def _go_env():
    env = dict(os.environ)
    ca = _ca_bundle()
    if ca:
        env["SSL_CERT_FILE"] = ca
    env.setdefault("SSL_CERT_DIR", "")
    return env


def _free_port():
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


def _find_live_wireproxy(cfg):
    """Return '127.0.0.1:PORT' if the previous run's wireproxy is still alive and healthy."""
    try:
        conf = egress_data_dir(cfg) / "wireproxy.conf"
        txt = conf.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""
    m = re.search(r"(?im)^\[http\]\s*\n\s*BindAddress\s*=\s*127\.0\.0\.1:(\d+)", txt)
    if not m:
        return ""
    port = m.group(1)
    r = subprocess.run(["pgrep", "-f", str(egress_data_dir(cfg) / "wireproxy.conf")], capture_output=True, text=True, timeout=10)
    if r.returncode != 0:
        return ""
    # confirm the listener answers
    try:
        op = urllib.request.build_opener(urllib.request.ProxyHandler({"http": f"http://127.0.0.1:{port}", "https": f"http://127.0.0.1:{port}"}))
        req = urllib.request.Request("https://www.cloudflare.com/cdn-cgi/trace", headers={"User-Agent": "pocketpool"})
        body = op.open(req, timeout=8).read().decode("utf-8", "replace")
        if "warp=on" in body:
            return f"http://127.0.0.1:{port}"
    except Exception:
        pass
    return ""


def kill_stale_wireproxy(cfg):
    try:
        pat = str(egress_data_dir(cfg) / "wireproxy.conf")
        subprocess.run(["pkill", "-f", pat], capture_output=True, timeout=10)
        dlog("wireproxy", f"killed stale wireproxy processes ({pat})")
    except Exception as e:
        dlog("wireproxy", f"stale wireproxy cleanup skipped: {e}", "WARN")


def _register_via_proot(wgcf, data_dir):
    class R:
        returncode = 1
        stdout = ""
        stderr = ""
    proot = resolve_bin("proot")
    resolv = _resolv_path()
    if not proot or not resolv:
        dlog("warp", f"proot retry unavailable proot={proot} resolv={resolv}", "WARN")
        return R()
    acct = data_dir / "wgcf-account.toml"
    try:
        if acct.exists():
            acct.unlink()
    except Exception:
        pass
    cmd = [proot, "-b", f"{resolv}:/etc/resolv.conf", wgcf, "register", "--accept-tos"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=90, cwd=str(data_dir), env=_go_env())
        dlog("warp", f"register(proot) rc={r.returncode} out={((r.stderr or '') + (r.stdout or ''))[-300:]!r}")
        return r
    except Exception as ex:
        dlog("warp", f"proot register failed: {ex}", "ERROR")
        return R()


def rotate_warp(cfg):
    e = cfg["egress"]
    wgcf = resolve_bin(e.get("wgcfBin") or "wgcf")
    if not wgcf:
        return {"ok": False, "backend": "warp", "error": "'wgcf' not found. Run: bash install.sh (or switch backend)."}
    ensure_dns()
    data_dir = egress_data_dir(cfg)
    try:
        subprocess.run([wgcf, "--version"], capture_output=True, timeout=10)
    except FileNotFoundError:
        return {"ok": False, "backend": "warp",
                "error": f"'{wgcf}' not found. Run: bash install.sh or switch backend.",
                "hint": "install.sh places wgcf in ~/.local/bin."}
    except Exception as ex:
        return {"ok": False, "backend": "warp", "error": str(ex)}

    acct = data_dir / "wgcf-account.toml"
    profile_path = data_dir / "wgcf-profile.conf"
    bak = data_dir / "wgcf-account.toml.bak"
    if acct.exists():
        try:
            if bak.exists():
                bak.unlink()
            acct.rename(bak)
            dlog("warp", "moved previous account aside (fresh registration for rotation)")
        except Exception as ex:
            dlog("warp", f"could not move account aside: {ex}", "WARN")
    try:
        r = subprocess.run([wgcf, "register", "--accept-tos"], capture_output=True, text=True, timeout=90, cwd=str(data_dir), env=_go_env())
        dlog("warp", f"register(fresh) rc={r.returncode} out={((r.stderr or '') + (r.stdout or ''))[-300:]!r}")
        if r.returncode != 0:
            r = _register_via_proot(wgcf, data_dir)
        if r.returncode != 0 and bak.exists():
            try:
                if acct.exists():
                    acct.unlink()
                bak.rename(acct)
                dlog("warp", "fresh register failed; restored previous account", "WARN")
            except Exception as ex:
                dlog("warp", f"restore failed: {ex}", "ERROR")
        g = subprocess.run(_maybe_proot(wgcf, ["generate"]), capture_output=True, text=True, timeout=60, cwd=str(data_dir), env=_go_env())
        dlog("warp", f"generate rc={g.returncode} out={((g.stderr or '') + (g.stdout or ''))[-300:]!r}")
    except subprocess.TimeoutExpired:
        return {"ok": False, "backend": "warp", "error": "wgcf register timeout"}
    except Exception as ex:
        return {"ok": False, "backend": "warp", "error": str(ex)}

    new_id = ""
    try:
        txt = acct.read_text(encoding="utf-8")
        m = re.search(r'client_id\s*=\s*"([^"]+)"', txt)
        if m:
            new_id = m.group(1)
    except Exception:
        pass

    res = {"ok": True, "backend": "warp", "identity": new_id or ("warp-" + secrets.token_hex(8)),
           "note": "New WARP identity registered."}
    try:
        profile_text = profile_path.read_text(encoding="utf-8")
    except Exception:
        profile_text = ""
    if not profile_text:
        # fall back: any .conf with an [Interface] section in the data dir
        for cand in sorted(data_dir.glob("*.conf")):
            try:
                txt = cand.read_text(encoding="utf-8")
            except Exception:
                continue
            if "[Interface]" in txt:
                profile_text = txt
                dlog("warp", f"wgcf-profile.conf missing; using {cand.name} ({len(txt)} bytes)", "WARN")
                break
    profile_state = f"len={len(profile_text)} acct={acct.exists()} profile={profile_path.exists()}"
    dlog("warp", f"profile check: {profile_state}; dir={[p.name for p in data_dir.glob('*')]}")
    if profile_text:
        wp = start_wireproxy(cfg, profile_text)
        res["wireproxy"] = wp
        if wp.get("ok") and wp.get("exit_ip"):
            res["exitIp"] = wp["exit_ip"]
        if not wp.get("ok"):
            res["ok"] = False
            res["error"] = wp.get("error", "wireproxy failed")
        elif not get_warp_proxy():
            tail = _wireproxy.get("lastError", "")
            res["ok"] = False
            res["error"] = "wireproxy exited (tunnel not running): " + (tail or "see debug.log")
            dlog("warp", f"wireproxy not running after start: {tail!r}", "ERROR")
    else:
        dlog("warp", "no usable profile found; rotation did NOT change IP", "ERROR")
        res["ok"] = False
        res["error"] = "wgcf profile not found (register/generate failed; see debug.log)"
    return res


def rotate_external(cfg):
    e = cfg["egress"]
    url = (e.get("externalServerUrl") or "").rstrip("/")
    if not url:
        return {"ok": False, "backend": "external", "error": "externalServerUrl is empty."}
    try:
        req = urllib.request.Request(url + "/_egress/rotate", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json"})
        resp = urllib.request.urlopen(req, timeout=60)
        data = json.loads(resp.read().decode("utf-8", "replace"))
        return {"ok": True, "backend": "external", "identity": data.get("identity", ""), "outcome": data.get("outcome", ""), "raw": data}
    except Exception as ex:
        return {"ok": False, "backend": "external", "error": str(ex)}


def rotate_tor(cfg):
    e = cfg["egress"]
    tor = e.get("torBin") or "tor"
    data_dir = egress_data_dir(cfg)
    try:
        subprocess.run([tor, "--version"], capture_output=True, timeout=10)
    except FileNotFoundError:
        return {"ok": False, "backend": "tor", "error": f"'{tor}' not found. Install tor or switch backend."}
    port = 9050 + (int(secrets.token_hex(2), 16) % 1000)
    torrc = data_dir / "torrc.rotate"
    torrc.write_text(
        f"SocksPort 127.0.0.1:{port}\nControlPort 127.0.0.1:{port+1}\n"
        f"CookieAuthentication 0\nDataDirectory {data_dir}/tordata\nClientOnly 1\nAvoidDiskWrites 1\n",
        encoding="utf-8",
    )
    (data_dir / "tordata").mkdir(exist_ok=True)
    proc = None
    try:
        proc = subprocess.Popen([tor, "-f", str(torrc)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        import time as _t
        ip = ""
        for _ in range(20):
            _t.sleep(1)
            try:
                r = subprocess.run(["curl", "-s", "--socks5-hostname", f"127.0.0.1:{port}",
                                    "https://check.torproject.org/api/ip"], capture_output=True, text=True, timeout=10)
                if r.returncode == 0 and "IP" in r.stdout:
                    ip = json.loads(r.stdout).get("IP", "")
                    break
            except Exception:
                continue
        return {"ok": bool(ip), "backend": "tor", "identity": "tor-circuit-" + secrets.token_hex(6),
                "exitIp": ip, "note": "New Tor circuit."}
    except Exception as ex:
        return {"ok": False, "backend": "tor", "error": str(ex)}
    finally:
        if proc:
            try:
                proc.terminate()
            except Exception:
                pass


_auto_rotate_paused_until = 0.0


def _paused_until():
    global _auto_rotate_paused_until
    if _auto_rotate_paused_until <= 0:
        try:
            _auto_rotate_paused_until = float(load_egress_state().get("autoRotatePausedUntil") or 0)
        except Exception:
            _auto_rotate_paused_until = 0.0
    return _auto_rotate_paused_until


def pause_auto_rotate(minutes=30):
    """Pause automatic rotations for N minutes (used while debugging over ADB). Survives restarts."""
    global _auto_rotate_paused_until
    try:
        m = float(minutes)
    except Exception:
        m = 30.0
    m = max(0.5, min(m, 24 * 60))
    _auto_rotate_paused_until = time.time() + m * 60
    try:
        st = load_egress_state()
        st["autoRotatePausedUntil"] = _auto_rotate_paused_until
        save_egress_state()
    except Exception as ex:
        dlog("rotate", f"could not persist pause: {ex}", "WARN")
    dlog("rotate", f"auto-rotate paused for {m:g} min (debug session)")
    return {"pausedUntil": datetime.fromtimestamp(_auto_rotate_paused_until, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "minutes": m}


def resume_auto_rotate():
    global _auto_rotate_paused_until
    _auto_rotate_paused_until = 0.0
    try:
        st = load_egress_state()
        st.pop("autoRotatePausedUntil", None)
        save_egress_state()
    except Exception:
        pass


def auto_rotate_paused():
    return time.time() < _paused_until()


def auto_rotate_allowed(cfg):
    """Automatic rotations run only in auto mode and when nobody paused them."""
    e = cfg.get("egress", {})
    if e.get("rotateMode", "auto") != "auto":
        return False
    if auto_rotate_paused():
        dlog("rotate", "auto-rotate is paused (debug session) -> skipping", "WARN")
        return False
    return True


def rotate_identity(cfg, backend=None):
    if not _rotate_lock.acquire(blocking=False):
        dlog("rotate", "another rotation in progress; skipping", "WARN")
        return {"ok": False, "backend": backend or cfg["egress"].get("backend", "warp"), "error": "rotation already in progress"}
    try:
        return _rotate_identity_locked(cfg, backend)
    finally:
        _rotate_lock.release()


def _rotate_identity_locked(cfg, backend=None):
    backend = backend or cfg["egress"].get("backend", "warp")
    dlog("rotate", f"start backend={backend} hourly={load_egress_state().get('hourlyCount')}/{cfg['egress'].get('maxRotationsPerHour')}")
    global _last_rotate_at
    _now = time.time()
    if _now - _last_rotate_at < 20:
        dlog("rotate", "cooldown: reusing current tunnel", "WARN")
        _st = load_egress_state()
        return {"ok": True, "backend": backend, "identity": _st.get("currentIdentity", ""), "skipped": True,
                "state": {"hourlyCount": _st.get("hourlyCount", 0), "currentIdentity": _st.get("currentIdentity", ""),
                          "currentExitIp": _st.get("currentExitIp", ""), "burnedIps": len(_st.get("burnedIps", []))}}
    _last_rotate_at = _now
    if not hourly_cap_ok(cfg):
        return {"ok": False, "backend": backend, "error": "Hourly rotation cap reached."}

    old_ip = load_egress_state().get("currentExitIp", "")
    if backend == "warp":
        res = rotate_warp(cfg)
    elif backend == "external":
        res = rotate_external(cfg)
    elif backend == "tor":
        res = rotate_tor(cfg)
    else:
        res = {"ok": True, "backend": "none", "identity": "identity-" + secrets.token_hex(8),
               "note": "Backend none: counters only."}

    st = load_egress_state()
    old_identity = st.get("currentIdentity", "")
    new_identity = res.get("identity", "")
    if res.get("ok"):
        st["hourlyCount"] = st.get("hourlyCount", 0) + 1
        st["currentIdentity"] = new_identity
        new_ip = res.get("exitIp") or probe_exit_ip()
        if new_ip:
            st["currentExitIp"] = new_ip
        if old_ip:
            burn_ip(old_ip, backend)
        st["rotations"].append({"time": now_iso(), "backend": backend, "oldIdentity": old_identity,
                                "newIdentity": new_identity, "oldIp": old_ip, "newIp": res.get("exitIp", ""), "outcome": "ok"})
        if len(st["rotations"]) > 100:
            st["rotations"] = st["rotations"][-100:]
        save_egress_state()
    else:
        st["rotations"].append({"time": now_iso(), "backend": backend, "oldIdentity": old_identity,
                                "newIdentity": "", "outcome": "failed", "error": res.get("error", "")})
        if len(st["rotations"]) > 100:
            st["rotations"] = st["rotations"][-100:]
        save_egress_state()
    dlog("rotate", f"result ok={res.get('ok')} identity={res.get('identity','')} exit={res.get('exitIp','')} err={res.get('error','')}")
    res["state"] = {"hourlyCount": st.get("hourlyCount", 0), "currentIdentity": st.get("currentIdentity", ""),
                    "currentExitIp": st.get("currentExitIp", ""), "burnedIps": len(st.get("burnedIps", []))}
    return res


def reset_usage_counters(cfg):
    st = load_egress_state()
    st["usage"] = {"requests": 0, "lastReset": now_iso()}
    save_egress_state()
    return {"requests": 0, "lastReset": st["usage"]["lastReset"]}


def reset_and_rotate(cfg, backend=None):
    counters = reset_usage_counters(cfg)
    rot = rotate_identity(cfg, backend)
    return {"counters": counters, "rotation": rot}


def _resp_status(resp):
    return getattr(resp, "status", None) or getattr(resp, "code", 200)


def detect_limit_error(status, body_text):
    if status in (402, 403, 429):
        return True
    t = (body_text or "").lower()
    keys = ["shared-pool-limit", "free-limit", "free_limit", "freeusage", "rate limit", "ratelimit",
            "quota", "usage limit", "limit reached", "too many requests", "free usage limit",
            "connect a provider", "subscribe to opencode", "switch models"]
    return any(k in t for k in keys)


# --------------------------------------------------------------------------
# Proxy to OpenCode Free (+ auto-rotate on limit)
# --------------------------------------------------------------------------
_last_retry_after = 0


def _provider_headers(provider):
    """Wire identity per pool: only opencode.ai expects the official OpenCode shape."""
    base = (provider.get("baseUrl") or "").lower()
    if "opencode.ai" in base:
        return {"User-Agent": "opencode/stable/2.3.0/cli", "x-opencode-client": "cli"}
    h = {"User-Agent": "PocketPool/1.3"}
    for k, v in (provider.get("headers") or {}).items():
        h[str(k)] = str(v)
    return h


def _provider_uses_warp(provider):
    """WARP only where it helps (opencode.ai shared pool); other pools go direct."""
    if provider.get("useWarp") is not None:
        return bool(provider.get("useWarp"))
    return "opencode.ai" in (provider.get("baseUrl") or "").lower()


_KILO_TEXT_CHAIN = ["kilo-auto/free", "upstage/solar-mini-4-5-free", "reflection/beam-contributor",
                    "stealth/glyph-cluster", "nvidia/nemotron-3.5-lightning:free"]
_KILO_VISION_CHAIN = ["particle-ai/particle-1:free", "nvidia/nemotron-3.5-super-vl:free",
                      "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free", "openrouter/free"]
_KILO_RETRY_STATUSES = (400, 404, 413, 422, 429, 503)


def _is_kilo(provider):
    return "kilo.ai" in (provider.get("baseUrl") or "").lower()


def _body_has_image(body):
    for m in body.get("messages") or []:
        c = m.get("content")
        if isinstance(c, list):
            for part in c:
                if isinstance(part, dict) and part.get("type") in ("image_url", "input_image", "image"):
                    return True
    return False


def _kilo_model_chain(provider, body):
    """Kilo candidate models in order. With an image, only vision models work:
    kilo-auto/free is a text-only router. Without one, the router goes first and
    the plain text models follow; a refusal retries the next model because
    kilo-auto occasionally lands on an upstream with a strict content filter."""
    if not _is_kilo(provider):
        return [body.get("model") or (provider.get("models") or [""])[0]]
    if _body_has_image(body):
        # vision only: kilo-auto/free (and the plain text models) cannot read images
        chain = list(_KILO_VISION_CHAIN)
        for m in (provider.get("models") or []):
            if m and m not in chain and m != "kilo-auto/free":
                chain.insert(0, m)
        return chain
    chain = list(_KILO_TEXT_CHAIN)
    for m in (provider.get("models") or []):
        if m and m not in chain:
            chain.insert(0, m)
    return chain


def _call_with_chain(provider, body, timeout=None):
    """call_provider with per-model retry on the Kilo gateway.
    Returns (status, ctype, data, model_used)."""
    chain = _kilo_model_chain(provider, body)
    if not _is_kilo(provider):
        st, ct, data = call_provider(provider, body, timeout=timeout)
        return st, ct, data, body.get("model")
    last = (0, "application/json", b"", body.get("model"))
    for i, model in enumerate(chain):
        b = dict(body)
        b["model"] = model
        st, ct, data = call_provider(provider, b, timeout=timeout)
        last = (st, ct, data, model)
        if st == 200:
            if i:
                dlog("pool", f"Kilo answered with fallback model {model} after {i} refusal(s)")
            return last
        if st not in _KILO_RETRY_STATUSES or i == len(chain) - 1:
            break
        dlog("pool", f"Kilo model {model} refused status={st}; trying {chain[i + 1]}", "WARN")
    return last


def _split_http_blocks(raw):
    """Return (headers_text, body_text) from `curl -D -` output.

    Handles LF or CRLF, a proxy CONNECT prelude and 1xx interim blocks.
    """
    blocks = []
    rest = raw
    while True:
        i = rest.find("\r\n\r\n")
        j = rest.find("\n\n")
        if i == -1 and j == -1:
            break
        if i != -1 and (j == -1 or i < j):
            block, rest = rest[:i], rest[i + 4:]
        else:
            block, rest = rest[:j], rest[j + 2:]
        first = block.split("\n", 1)[0].strip()
        if not first.startswith("HTTP/"):
            # not a header block: put it back and stop
            rest = block + "\n\n" + rest
            break
        if "Connection established" in first:
            continue  # proxy CONNECT prelude
        parts = first.split()
        if len(parts) >= 2 and parts[1].isdigit() and 100 <= int(parts[1]) < 200:
            continue  # interim response
        blocks.append(block)
        break
    return ("\n".join(blocks), rest) if blocks else ("", rest)


def _payload_file(payload):
    """Write the JSON payload to a temp file and return its path.
    curl then reads it with --data-binary @FILE: no argv size limit (E2BIG) and
    no stdin pipe deadlock when a long conversation is several hundred KB."""
    fd, path = tempfile.mkstemp(prefix="pocketpool_", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(payload)
    return path


def _unlink_quiet(path):
    try:
        os.unlink(path)
    except Exception:
        pass


def call_provider(provider, body, timeout=None):
    """Call a provider through curl; returns (status, content_type, body_bytes)."""
    global _last_retry_after
    base = provider.get("baseUrl", "").rstrip("/")
    if not base:
        raise ValueError("provider baseUrl is empty")
    url = base + "/chat/completions"
    payload = json.dumps(body)
    # floor of 5 min: heavy tasks on a big context can legitimately take longer than the old 120 s
    to = int(timeout or max(int(provider.get("timeout", 120)), 300))
    # payload via temp file: a conversation can exceed Linux's ~128 KB single-argument limit (E2BIG)
    pfile = _payload_file(payload)
    cmd = _curl_prefix() + ["-sS", "-X", "POST", url,
           "-H", "Content-Type: application/json",
           "-H", "Accept: application/json",
           "--connect-timeout", "15",
           "--max-time", str(to + 10),
           "-D", "-",
           "-w", "\n---LARPSTATUS:%{http_code}---",
           "--data-binary", "@" + pfile]
    for _k, _v in _provider_headers(provider).items():
        cmd += ["-H", f"{_k}: {_v}"]
    if provider.get("apiKey"):
        cmd += ["-H", "Authorization: Bearer " + provider["apiKey"]]
    warp_proxy = get_warp_proxy() if _provider_uses_warp(provider) else ""
    if warp_proxy:
        cmd += ["-x", warp_proxy]
        if _force_ipv6:
            cmd += ["-6"]
    dlog("provider", f"POST {url} via={'warp:' + warp_proxy if warp_proxy else 'direct'} model={body.get('model')}")
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=to + 20, env=_curl_env())
    except FileNotFoundError:
        raise RuntimeError("curl not found. Run: pkg install curl")
    except subprocess.TimeoutExpired:
        raise RuntimeError("request provider timeout")
    # Tunnel timed out without any response: try direct once (the tunnel is only an optimisation)
    if warp_proxy and (r.returncode == 28 or (r.stdout or b"") == b""):
        dlog("provider", f"via tunnel gave no response (rc={r.returncode}); retrying direct once", "WARN")
        direct = [c for c in cmd if c != "-x" and c != warp_proxy and c != "-6"]
        try:
            r = subprocess.run(direct, capture_output=True, timeout=to + 20, env=_curl_env())
        except subprocess.TimeoutExpired:
            raise RuntimeError("request provider timeout")

    _unlink_quiet(pfile)
    raw = (r.stdout or b"").decode("utf-8", "replace")
    status = 0
    m = re.search(r"---LARPSTATUS:(\d+)---", raw)
    if m:
        status = int(m.group(1))
        raw = raw[: m.start()] + raw[m.end():]
    if status == 0:
        _err = (r.stderr or b"").decode("utf-8", "replace").strip()[-200:]
        dlog("provider", f"curl failed rc={r.returncode} cmd={cmd[:3]} stderr={_err!r} stdout={raw[:80]!r}", "WARN")
    # split headers & body (-D - prints headers before body). Tolerate CRLF/LF,
    # proxy CONNECT preludes and repeated header blocks.
    header_txt, body_txt = _split_http_blocks(raw)
    ctype = "application/json"
    cm = re.search(r"(?im)^content-type:\s*([^\r\n]+)", header_txt)
    if cm:
        ctype = cm.group(1).strip().split(";")[0]
    _ra = 0
    _rm = re.search(r"(?im)^retry-after:\s*(\d+)", header_txt)
    if _rm:
        _ra = int(_rm.group(1))
    _last_retry_after = _ra
    if status == 429:
        _note_pool_cooldown(provider.get("name", "?"), _ra)
    _xmodel = ""
    _xm = re.search(r"(?im)^x-kilo-resolved-model:\s*([^\r\n]+)", header_txt)
    if _xm:
        _xmodel = _xm.group(1).strip()
    dlog("provider", f"resp status={status} ctype={ctype} bytes={len(body_txt)}"
                     + (f" retry-after={_ra}s" if _ra else "")
                     + (f" model={_xmodel}" if _xmodel else ""), "WARN" if status >= 400 else "INFO")
    return status, ctype, body_txt.encode("utf-8")


def proxy_chat(handler, body):
    cfg = load_config()
    provider = find_provider(cfg, body.get("provider")) if body.get("provider") else None
    if not provider:
        provider = _provider_for_body(cfg, body)
    if not provider:
        handler.send_json({"error": {"message": "No provider configured."}}, status=500)
        return

    if not body.get("model") and provider.get("models"):
        body["model"] = provider["models"][0]
    _fit_model(provider, body)

    st = load_egress_state()
    st["usage"]["requests"] = st["usage"].get("requests", 0) + 1
    save_egress_state()
    dlog("chat", f"req token={body.get('_tokenName','?')} model={body.get('model')} provider={provider['name']} stream={bool(body.get('stream'))}")
    if body.get("stream"):
        return proxy_chat_stream(handler, provider, body, cfg)

    def do_request():
        st, ct, data, used = _call_with_chain(provider, body)
        if used:
            body["model"] = used
        return st, ct, data

    try:
        status, ctype, data = do_request()
    except Exception as e:
        handler.send_json({"error": {"message": f"Failed to reach provider: {e}"}}, status=502)
        return

    # Free pool refused -> try the other keyless free pool first (no rotation burned)
    if status >= 400 and detect_limit_error(status, data.decode("utf-8", "replace")):
        fb = fallback_provider(cfg, exclude=provider)
        if fb:
            fb_body = dict(body)
            fb_body["model"] = (fb.get("models") or ["kilo-auto/free"])[0]
            fb_body.pop("_tokenName", None)
            dlog("chat", f"pool {provider['name']} refused (status={status}); falling back to {fb['name']}")
            try:
                fst, fct, fdata, _fused = _call_with_chain(fb, fb_body)
                if fst == 200:
                    if _fused:
                        fb_body["model"] = _fused
                    handler.send_response(200)
                    handler.send_header("Content-Type", fct)
                    handler.send_header("Access-Control-Allow-Origin", "*")
                    handler.send_header("X-PocketPool-Pool", fb["name"])
                    handler.send_header("Content-Length", str(len(fdata)))
                    handler.end_headers()
                    handler.wfile.write(fdata)
                    handler.wfile.flush()
                    log_activity({"time": now_iso(), "token": body.get("_tokenName", "?"), "model": fb_body["model"],
                                  "provider": fb["name"], "status": 200, "stream": False})
                    return
                dlog("chat", f"fallback {fb['name']} failed status={fst}", "WARN")
            except Exception as ex:
                dlog("chat", f"fallback {fb['name']} error: {ex}", "WARN")

    if status == 0 and cfg["egress"].get("backend") not in (None, "none") and _provider_uses_warp(provider):
        dlog("chat", "provider connect failed (status=0) -> rotating tunnel", "WARN")
        rot = {"ok": False}
        try:
            status, ctype, data = do_request()
        except Exception:
            pass
        if status == 0:
            rot = rotate_identity(cfg) if auto_rotate_allowed(cfg) else {"ok": False, "error": "auto-rotate paused"}
        else:
            rot = {"ok": True}
        if not rot.get("ok") and "already in progress" in str(rot.get("error", "")):
            for _ in range(40):
                if not _rotate_lock.locked():
                    break
                time.sleep(0.5)
            rot = {"ok": True}
        if rot.get("ok"):
            try:
                status, ctype, data = do_request()
            except Exception as e:
                handler.send_json({"error": {"message": f"Failed after rotate: {e}"}}, status=502)
                return
    # Tunnel is dead and rotation is not allowed right now: the fallback free pool still works
    if status == 0:
        fb = fallback_provider(cfg, exclude=provider)
        if fb and not _provider_uses_warp(fb):
            fb_body = dict(body)
            fb_body["model"] = (fb.get("models") or ["kilo-auto/free"])[0]
            fb_body.pop("_tokenName", None)
            dlog("chat", f"tunnel unavailable and rotation blocked; falling back to {fb['name']}")
            try:
                fst, fct, fdata, _fused = _call_with_chain(fb, fb_body)
                if fst == 200:
                    if _fused:
                        fb_body["model"] = _fused
                    status, ctype, data = fst, fct, fdata
                    provider = fb
                    body = fb_body
                else:
                    dlog("chat", f"fallback {fb['name']} failed status={fst}", "WARN")
            except Exception as ex:
                dlog("chat", f"fallback {fb['name']} error: {ex}", "WARN")
    # Auto-rotate on a limit only for the pool that actually uses the tunnel
    if auto_rotate_allowed(cfg) and _provider_uses_warp(provider) and detect_limit_error(status, data.decode("utf-8", "replace")):
        dlog("chat", f"LIMIT detected (status={status}) -> rotating", "WARN")
        rot = rotate_identity(cfg)
        if rot.get("ok") and cfg["egress"].get("resumeAfterRotation", True):
            try:
                status, ctype, data = do_request()
            except Exception as e:
                handler.send_json({"error": {"message": f"Failed after rotate: {e}"}}, status=502)
                return

    if status == 0:
        handler.send_json({"error": {"message": "Provider connection failed via tunnel"}}, status=502)
        return
    try:
        handler.send_response(status)
        handler.send_header("Content-Type", ctype)
        handler.send_header("Access-Control-Allow-Origin", "*")
        handler.send_header("Content-Length", str(len(data)))
        handler.end_headers()
        handler.wfile.write(data)
        handler.wfile.flush()
    except Exception:
        pass  # klien mungkin disconnect

    log_activity({"time": now_iso(), "token": body.get("_tokenName", "?"), "model": body.get("model", "?"),
                  "provider": provider["name"], "status": status, "stream": bool(body.get("stream"))})


# --------------------------------------------------------------------------
# Update (git pull) — no re-download needed
# --------------------------------------------------------------------------
def git_rev():
    try:
        return subprocess.run(
            ["git", "-C", str(BASE_DIR), "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=10,
        ).stdout.strip()
    except Exception:
        return ""


def update_project():
    """Pull updates from GitHub (git pull --ff-only). No re-download needed."""
    before = git_rev()
    try:
        r = subprocess.run(
            ["git", "-C", str(BASE_DIR), "pull", "--ff-only"],
            capture_output=True, text=True, timeout=120,
        )
    except Exception as e:
        return {"ok": False, "error": str(e), "before": before, "after": before, "changed": False}
    after = git_rev()
    return {
        "ok": r.returncode == 0,
        "output": (r.stdout + r.stderr)[:500],
        "before": before, "after": after, "changed": before != after,
    }


def _responses_to_messages(body):
    """Convert Responses API input/tools into Chat Completions messages/tools."""
    msgs = []
    if body.get("instructions"):
        msgs.append({"role": "system", "content": body["instructions"]})
    inp = body.get("input")
    if isinstance(inp, str):
        msgs.append({"role": "user", "content": inp})
    elif isinstance(inp, list):
        for item in inp:
            if not isinstance(item, dict):
                continue
            itype = item.get("type")
            if itype == "function_call_output":
                msgs.append({"role": "tool", "tool_call_id": item.get("call_id", ""),
                             "content": str(item.get("output", ""))})
                continue
            if itype == "function_call":
                msgs.append({"role": "assistant", "content": None, "tool_calls": [{
                    "id": item.get("call_id", "call_" + secrets.token_hex(6)), "type": "function",
                    "function": {"name": item.get("name", ""), "arguments": item.get("arguments", "{}")}}]})
                continue
            if itype in ("reasoning", "item_reference"):
                continue
            role = item.get("role", "user")
            content = item.get("content")
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                parts = []
                images = []
                for p in content:
                    if isinstance(p, dict):
                        pt = p.get("type")
                        if pt in ("input_text", "text", "output_text"):
                            parts.append(p.get("text", ""))
                        elif pt in ("input_image", "image_url", "image"):
                            # keep images for vision models: Responses input_image -> chat image_url part
                            url = p.get("image_url") or p.get("url")
                            if isinstance(url, dict):
                                url = url.get("url")
                            if url:
                                images.append({"type": "image_url", "image_url": {"url": url}})
                    elif isinstance(p, str):
                        parts.append(p)
                text = "\n".join(parts)
                if images:
                    # a text-only model cannot read this: _body_has_image() picks a vision chain
                    chat_parts = ([{"type": "text", "text": text}] if text else []) + images
                    msgs.append({"role": role, "content": chat_parts})
                    continue
            else:
                text = str(content or "")
            msgs.append({"role": role, "content": text})
    if not msgs:
        msgs = [{"role": "user", "content": ""}]
    tools = []
    for t in body.get("tools") or []:
        if not isinstance(t, dict):
            continue
        if t.get("type") == "function":
            if isinstance(t.get("function"), dict):
                tools.append({"type": "function", "function": t["function"]})
            elif t.get("name"):
                tools.append({"type": "function", "function": {
                    "name": t["name"], "description": t.get("description", ""),
                    "parameters": t.get("parameters") or {"type": "object", "properties": {}}}})
    return msgs, tools


def _relay_responses_stream(out, handler, model):
    rid = "resp_" + secrets.token_hex(12)
    item_id = "msg_" + secrets.token_hex(12)
    created = int(datetime.now(timezone.utc).timestamp())
    seq = 0
    started = False
    full = ""
    usage = None
    reasoning_buf = []
    tool_calls = {}  # index -> {id, name, args}

    def base(status_str):
        return {"id": rid, "object": "response", "created_at": created, "status": status_str, "model": model, "output": []}

    def emit(event, data):
        nonlocal seq
        data = dict(data)
        data["sequence_number"] = seq
        seq += 1
        handler.wfile.write(f"event: {event}\ndata: {json.dumps(data)}\n\n".encode("utf-8"))
        handler.wfile.flush()

    created_sent = False

    def start_events():
        nonlocal created_sent
        if not created_sent:
            created_sent = True
            emit("response.created", {"type": "response.created", "response": base("in_progress")})
        emit("response.output_item.added", {"type": "response.output_item.added", "output_index": 0,
                                            "item": {"id": item_id, "type": "message", "status": "in_progress",
                                                     "role": "assistant", "content": []}})
        emit("response.content_part.added", {"type": "response.content_part.added", "item_id": item_id,
                                             "output_index": 0, "content_index": 0,
                                             "part": {"type": "output_text", "text": "", "annotations": []}})
    buf = b""
    while True:
        chunk = out.read1(4096) if hasattr(out, "read1") else out.read(4096)
        if not chunk:
            break
        buf += chunk
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            line = line.strip()
            if not line.startswith(b"data:"):
                continue
            payload = line[5:].strip()
            if payload == b"[DONE]":
                continue
            try:
                obj = json.loads(payload)
            except Exception:
                continue
            if obj.get("usage"):
                usage = obj["usage"]
            for ch in obj.get("choices", []) or []:
                delta = ch.get("delta") or {}
                if delta.get("reasoning"):
                    reasoning_buf.append(delta["reasoning"])
                for tc in delta.get("tool_calls") or []:
                    idx = tc.get("index", 0)
                    slot = tool_calls.setdefault(idx, {"id": "", "name": "", "args": ""})
                    if tc.get("id"):
                        slot["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        slot["name"] += fn["name"]
                    if fn.get("arguments"):
                        slot["args"] += fn["arguments"]
                text = (delta.get("content") or "")
                if text:
                    if not started:
                        started = True
                        start_events()
                    full += text
                    emit("response.output_text.delta", {"type": "response.output_text.delta", "item_id": item_id,
                                                         "output_index": 0, "content_index": 0, "delta": text})
    if not created_sent:
        emit("response.created", {"type": "response.created", "response": base("in_progress")})
    if not started:
        started = True
        start_events()
    emit("response.output_text.done", {"type": "response.output_text.done", "item_id": item_id,
                                        "output_index": 0, "content_index": 0, "text": full})
    emit("response.content_part.done", {"type": "response.content_part.done", "item_id": item_id,
                                         "output_index": 0, "content_index": 0,
                                         "part": {"type": "output_text", "text": full, "annotations": []}})
    emit("response.output_item.done", {"type": "response.output_item.done", "output_index": 0,
                                        "item": {"id": item_id, "type": "message", "status": "completed",
                                                 "role": "assistant",
                                                 "content": [{"type": "output_text", "text": full, "annotations": []}]}})
    # reasoning (Kilo/OpenCode free models often answer in the reasoning field when hidden)
    out_items = [{"id": item_id, "type": "message", "status": "completed", "role": "assistant",
                  "content": [{"type": "output_text", "text": full, "annotations": []}]}]
    if reasoning_buf:
        rt = "".join(reasoning_buf)
        emit("response.reasoning_summary_text.delta", {"type": "response.reasoning_summary_text.delta",
                                                       "item_id": item_id, "output_index": 1,
                                                       "summary_index": 0, "delta": rt})
        emit("response.reasoning_summary_text.done", {"type": "response.reasoning_summary_text.done",
                                                      "item_id": item_id, "output_index": 1,
                                                      "summary_index": 0, "text": rt})
        out_items.append({"id": "rs_" + secrets.token_hex(8), "type": "reasoning", "status": "completed",
                          "summary": [{"type": "summary_text", "text": rt}]})
    # function calls (tool_calls) relayed as response function_call items
    for idx in sorted(tool_calls):
        tc = tool_calls[idx]
        if not tc.get("name"):
            continue
        call_id = tc.get("id") or ("call_" + secrets.token_hex(8))
        fc_item = {"id": "fc_" + secrets.token_hex(8), "type": "function_call", "status": "completed",
                   "call_id": call_id, "name": tc["name"], "arguments": tc.get("args") or "{}"}
        emit("response.output_item.added", {"type": "response.output_item.added", "output_index": 1 + len(out_items),
                                            "item": {**fc_item, "status": "in_progress", "arguments": ""}})
        emit("response.function_call_arguments.delta", {"type": "response.function_call_arguments.delta",
                                                        "item_id": fc_item["id"], "output_index": 1 + len(out_items),
                                                        "delta": tc.get("args") or "{}"})
        emit("response.function_call_arguments.done", {"type": "response.function_call_arguments.done",
                                                       "item_id": fc_item["id"], "output_index": 1 + len(out_items),
                                                       "arguments": tc.get("args") or "{}"})
        emit("response.output_item.done", {"type": "response.output_item.done",
                                           "output_index": 1 + len(out_items), "item": fc_item})
        out_items.append(fc_item)
    comp = base("completed")
    comp["output"] = out_items
    if usage:
        comp["usage"] = {"input_tokens": usage.get("prompt_tokens", 0),
                         "output_tokens": usage.get("completion_tokens", 0),
                         "total_tokens": usage.get("total_tokens", 0)}
    emit("response.completed", {"type": "response.completed", "response": comp})
    handler.wfile.write(b"data: [DONE]\n\n")
    handler.wfile.flush()


def handle_responses(handler, body, token_name):
    cfg = load_config()
    provider = find_provider(cfg, body.get("provider")) if body.get("provider") else None
    if not provider:
        provider = _provider_for_body(cfg, body)
    if not provider:
        handler.send_json({"error": {"message": "No provider configured."}}, status=500)
        return
    msgs, tools = _responses_to_messages(body)
    chat_body = {"model": body.get("model") or (provider.get("models") or ["big-pickle"])[0],
                 "messages": msgs, "stream": bool(body.get("stream"))}
    _fit_model(provider, chat_body)
    if tools:
        chat_body["tools"] = tools
    if body.get("tool_choice") is not None:
        tc = body["tool_choice"]
        if isinstance(tc, dict) and tc.get("type") == "function" and tc.get("name"):
            tc = {"type": "function", "function": {"name": tc["name"]}}
        chat_body["tool_choice"] = tc
    if body.get("parallel_tool_calls") is not None:
        chat_body["parallel_tool_calls"] = body["parallel_tool_calls"]
    if body.get("max_output_tokens"):
        chat_body["max_tokens"] = body["max_output_tokens"]
    for k in ("temperature", "top_p"):
        if k in body:
            chat_body[k] = body[k]
    st = load_egress_state()
    st["usage"]["requests"] = st["usage"].get("requests", 0) + 1
    save_egress_state()
    dlog("responses", f"req token={token_name} model={chat_body['model']} stream={chat_body['stream']}")
    if chat_body["stream"]:
        chat_body["_tokenName"] = token_name
        return proxy_chat_stream(handler, provider, chat_body, cfg, transform=True)
    try:
        status, ctype, data, _used = _call_with_chain(provider, chat_body)
        if _used:
            chat_body["model"] = _used
    except Exception as e:
        handler.send_json({"error": {"message": f"Failed to reach provider: {e}"}}, status=502)
        return
    if status >= 400 and detect_limit_error(status, data.decode("utf-8", "replace")):
        fb = fallback_provider(cfg, exclude=provider)
        if fb:
            fb_body = dict(chat_body)
            fb_body["model"] = (fb.get("models") or ["kilo-auto/free"])[0]
            dlog("responses", f"pool {provider['name']} refused (status={status}); falling back to {fb['name']}")
            try:
                fst, fct, fdata, _fused = _call_with_chain(fb, fb_body)
                if fst == 200:
                    status, ctype, data, provider = fst, fct, fdata, fb
                    chat_body["model"] = _fused or fb_body["model"]
            except Exception as ex:
                dlog("responses", f"fallback error: {ex}", "WARN")
    if status == 0 and cfg["egress"].get("backend") not in (None, "none") and _provider_uses_warp(provider):
        if auto_rotate_allowed(cfg) and rotate_identity(cfg).get("ok"):
            try:
                status, ctype, data, _used = _call_with_chain(provider, chat_body)
            except Exception:
                pass
    if status != 200:
        if auto_rotate_allowed(cfg) and _provider_uses_warp(provider) and detect_limit_error(status, data.decode("utf-8", "replace")):
            if rotate_identity(cfg).get("ok"):
                try:
                    status, ctype, data, _used = _call_with_chain(provider, chat_body)
                except Exception:
                    pass
        if status != 200:
            try:
                handler.send_response(status)
                handler.send_header("Content-Type", ctype)
                handler.send_header("Access-Control-Allow-Origin", "*")
                if _last_retry_after:
                    handler.send_header("Retry-After", str(_last_retry_after))
                handler.send_header("Content-Length", str(len(data)))
                handler.end_headers()
                handler.wfile.write(data)
                handler.wfile.flush()
            except Exception:
                pass
            return
    try:
        obj = json.loads(data.decode("utf-8", "replace"))
        msg = obj["choices"][0]["message"]
        text = msg.get("content") or ""
        usage = obj.get("usage") or {}
    except Exception:
        try:
            handler.send_response(status)
            handler.send_header("Content-Type", ctype)
            handler.send_header("Content-Length", str(len(data)))
            handler.end_headers()
            handler.wfile.write(data)
            handler.wfile.flush()
        except Exception:
            pass
        return
    rid = "resp_" + secrets.token_hex(12)
    out_items = [{"id": "msg_" + secrets.token_hex(12), "type": "message", "status": "completed",
                  "role": "assistant", "content": [{"type": "output_text", "text": text, "annotations": []}]}]
    if msg.get("reasoning"):
        out_items.append({"id": "rs_" + secrets.token_hex(8), "type": "reasoning", "status": "completed",
                          "summary": [{"type": "summary_text", "text": msg["reasoning"]}]})
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function") or {}
        if not fn.get("name"):
            continue
        out_items.append({"id": "fc_" + secrets.token_hex(8), "type": "function_call", "status": "completed",
                          "call_id": tc.get("id") or ("call_" + secrets.token_hex(8)),
                          "name": fn["name"], "arguments": fn.get("arguments") or "{}"})
    resp = {"id": rid, "object": "response", "created_at": int(datetime.now(timezone.utc).timestamp()),
            "status": "completed", "model": chat_body["model"], "output": out_items,
            "usage": {"input_tokens": usage.get("prompt_tokens", 0),
                      "output_tokens": usage.get("completion_tokens", 0),
                      "total_tokens": usage.get("total_tokens", 0)}}
    handler.send_json(resp)
    log_activity({"time": now_iso(), "token": token_name, "model": chat_body["model"],
                  "provider": provider["name"], "status": status, "stream": False})


def _watchdog_loop(cfg):
    _cycle = 0
    while True:
        time.sleep(30)
        _cycle += 1
        try:
            if cfg["egress"].get("backend") != "warp":
                continue
            proxy = get_warp_proxy()
            dead = not proxy
            if proxy and _cycle % 2 == 0:
                try:
                    opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
                    req = urllib.request.Request("https://www.cloudflare.com/cdn-cgi/trace", headers={"User-Agent": "pocketpool"})
                    _body = opener.open(req, timeout=6).read().decode("utf-8", "replace")
                    if "warp=on" not in _body:
                        dead = True
                except Exception:
                    dead = True
            if dead and auto_rotate_allowed(cfg):
                dlog("watchdog", "tunnel unhealthy (IP/trace) -> rotating", "WARN")
                rotate_identity(cfg, "warp")
        except Exception as ex:
            dlog("watchdog", f"error: {ex}", "WARN")


_selftest = {"running": False, "results": [], "best": None, "startedAt": ""}


def _is_impersonate(binary):
    base = os.path.basename(binary or "").lower()
    return any(k in base for k in ("impersonate", "chrome", "firefox", "safari", "edge"))


def _st_call(binary, url, payload, warp_proxy, use_ipv6, headers_profile, timeout=20):
    pfile = _payload_file(payload)
    cmd = _curl_prefix(binary) + ["-sS", "-X", "POST", url,
           "-H", "Content-Type: application/json",
           "--connect-timeout", "10", "--max-time", str(timeout),
           "-w", "\n---ST:%{http_code}---", "--data-binary", "@" + pfile]
    if headers_profile == "opencode":
        cmd += ["-H", "User-Agent: opencode/stable/2.3.0/cli", "-H", "x-opencode-client: cli"]
    if warp_proxy:
        cmd += ["-x", warp_proxy]
    if use_ipv6:
        cmd += ["-6"]
    t0 = time.time()
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout + 10, env=_curl_env())
        _unlink_quiet(pfile)
        raw = (r.stdout or b"").decode("utf-8", "replace")
        status = 0
        body = raw
        m = re.search(r"---ST:(\d+)---", raw)
        if m:
            status = int(m.group(1))
            body = raw[:m.start()]
        err = (r.stderr or b"").decode("utf-8", "replace").strip()[-160:]
    except Exception as e:
        status, body, err = 0, "", str(e)[:160]
    _unlink_quiet(pfile)
    return {"status": status, "ms": int((time.time() - t0) * 1000), "body": body.strip()[:160], "err": err}


def run_selftest(cfg):
    global _transport_override, _force_ipv6, _header_profile
    if _selftest["running"]:
        return
    _selftest.update(running=True, results=[], best=None, startedAt=now_iso())
    provider = default_provider(cfg)
    if not provider:
        _selftest["running"] = False
        return
    url = provider.get("baseUrl", "").rstrip("/") + "/chat/completions"
    dlog("selftest", "pool probe: " + json.dumps([{"name": q["name"], "live": q["live"]} for q in pool_status(cfg)["pools"]]))
    payload = json.dumps({"model": (provider.get("models") or ["big-pickle"])[0], "max_tokens": 8,
                          "messages": [{"role": "user", "content": "Reply with OK"}]})
    bins = []
    for n in ("curl-impersonate", "curl_chrome151", "curl_chrome150", "curl-impersonate-chrome", "curl"):
        p = resolve_bin(n)
        if p and p not in bins and os.path.exists(p):
            bins.append(p)
    combos = []
    for route in ("warp", "direct"):
        if route == "warp":
            # make sure the tunnel is healthy before testing the warp route
            proxy = get_warp_proxy()
            if not proxy:
                rotate_identity(cfg, "warp")
                for _wait in range(12):
                    time.sleep(2)
                    proxy = get_warp_proxy()
                    if proxy:
                        break
            if not proxy:
                _selftest["results"].append({"combo": "warp", "status": 0, "ms": 0, "body": "", "err": "tunnel not up"})
                dlog("selftest", "warp route skipped: tunnel not up", "WARN")
                continue
        for b in bins:
            hprofiles = ["opencode", "none"] if _is_impersonate(b) else ["opencode"]
            for hp in hprofiles:
                combos.append((route, b, hp, True))
        if route == "direct" and bins:
            combos.append(("direct", bins[-1], "opencode", False))
    dlog("selftest", f"running {len(combos)} combos bins={bins}")
    for (route, b, hp, v6) in combos:
        if _selftest["best"]:
            break
        wp = get_warp_proxy() if route == "warp" else ""
        res = _st_call(b, url, payload, wp, v6, hp)
        entry = {"route": route, "binary": b, "headers": hp, "ipv6": v6, **res}
        _selftest["results"].append(entry)
        dlog("selftest", f"{route} {b.split('/')[-1]} hp={hp} v6={v6} -> {res['status']} {res['ms']}ms {res['body'][:60]!r} err={res['err'][:60]!r}")
        if res["status"] == 200:
            _selftest["best"] = entry
            _transport_override = b
            _force_ipv6 = v6
            _header_profile = hp
            _curl_bin_cache.clear()
            cfg["egress"]["transportBinary"] = b
            cfg["egress"]["forceIpv6"] = v6
            cfg["egress"]["headerProfile"] = hp
            with _lock:
                save_config()
            dlog("selftest", f"BEST applied: {entry}")
    _selftest["running"] = False
    dlog("selftest", f"done best={_selftest['best']}")


class _ChunkWriter:
    """Writes chunked-transfer-encoding frames to a raw wfile."""

    def __init__(self, wfile):
        self._w = wfile
        self._done = False

    def write(self, b):
        if not b:
            return 0
        if isinstance(b, str):
            b = b.encode("utf-8")
        self._w.write(b"%x\r\n" % len(b) + b + b"\r\n")
        return len(b)

    def flush(self):
        try:
            self._w.flush()
        except Exception:
            pass

    def end(self):
        if self._done:
            return
        self._done = True
        try:
            self._w.write(b"0\r\n\r\n")
            self._w.flush()
        except Exception:
            pass


class _Shim:
    """Adapter so _relay_responses_stream can write through a _ChunkWriter."""

    def __init__(self, cw):
        self.wfile = cw


def _drop_pfiles(pfiles):
    for path in list(pfiles):
        _unlink_quiet(path)
    pfiles.clear()


def proxy_chat_stream(handler, provider, body, cfg, transform=False):
    """Relay SSE incrementally (headers dumped to a temp file, body streamed)."""
    pfiles = []
    try:
        return _proxy_chat_stream_inner(handler, provider, body, cfg, transform, pfiles)
    finally:
        _drop_pfiles(pfiles)


def _proxy_chat_stream_inner(handler, provider, body, cfg, transform=False, pfiles=None):
    import time as _t
    if pfiles is None:
        pfiles = []
    to = int(provider.get("streamTimeout") or max(int(provider.get("timeout", 120)), 900))  # 15 min floor for long generations
    base = provider.get("baseUrl", "").rstrip("/")
    url = base + "/chat/completions"
    chain = _kilo_model_chain(provider, body) if _is_kilo(provider) else [body.get("model") or ""]
    _mi = 0
    if chain and chain[0]:
        body["model"] = chain[0]
    payload = json.dumps(body)
    if provider.get("apiKey"):
        auth = "Bearer " + provider["apiKey"]
    else:
        auth = None
    retried = False
    _switched = False
    _tries = 0
    _direct_try = False
    while True:
        _drop_pfiles(pfiles)  # previous attempt's temp payload, if any
        warp_proxy = get_warp_proxy() if _provider_uses_warp(provider) else ""
        if _direct_try:
            warp_proxy = ""
        pfile = _payload_file(payload)
        pfiles.append(pfile)
        cmd = _curl_prefix() + ["-sS", "-N", "-X", "POST", url,
               "-H", "Content-Type: application/json", "-H", "Accept: text/event-stream",
               "--connect-timeout", "15", "--max-time", str(to + 10),
               "-D", "-", "--data-binary", "@" + pfile]
        for _k, _v in _provider_headers(provider).items():
            cmd += ["-H", f"{_k}: {_v}"]
        if auth:
            cmd += ["-H", "Authorization: " + auth]
        if warp_proxy:
            cmd += ["-x", warp_proxy]
            if _force_ipv6:
                cmd += ["-6"]
        dlog("provider", f"STREAM POST {url} via={'warp:' + warp_proxy if warp_proxy else 'direct'} model={body.get('model')}")
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=_curl_env())
        except FileNotFoundError:
            _unlink_quiet(pfile)
            handler.send_json({"error": {"message": "curl not found. Run: pkg install curl"}}, status=502)
            return
        # Read response headers straight from curl's stdout pipe.
        # Via an HTTP proxy the first block is the CONNECT prelude; skip it.
        out = proc.stdout

        def _read_block():
            lines = []
            while True:
                ln = out.readline()
                if not ln:
                    break
                lines.append(ln)
                if ln in (b"\r\n", b"\n"):
                    break
            return b"".join(lines)

        # Read header blocks until a final status: skip proxy CONNECT preludes and
        # interim 1xx responses (Vercel/Cloudflare often send 103 Early Hints before 200).
        head = b""
        status, ctype = 0, "text/event-stream"
        for _guard in range(8):
            block = _read_block()
            if not block:
                break
            first = block.splitlines()[0] if block.splitlines() else b""
            if b"Connection established" in first:
                continue
            m = re.search(rb"HTTP/\S+ (\d+)", first)
            if not m:
                head = block
                break
            code = int(m.group(1))
            if 100 <= code < 200:
                continue
            head = block
            status = code
            break
        _cm = re.search(rb"(?im)^content-type:\s*([^\r\n]+)", head)
        if _cm:
            ctype = _cm.group(1).decode(errors="replace").strip().split(";")[0]
        if status == 0:
            _err = ""
            try:
                proc.wait(timeout=3)          # curl has already exited on a connect failure
                _err = (proc.stderr.read() or b"").decode("utf-8", "replace").strip()[-200:]
            except Exception:
                pass
            try:
                proc.kill()
            except Exception:
                pass
            dlog("provider", f"stream connect failed status=0 cmd={cmd[:3]} stderr={_err!r}", "WARN")
        if status == 0 and not _direct_try and warp_proxy:
            # the tunnel timed out or died before any response: try direct once before rotating
            try:
                proc.kill()
            except Exception:
                pass
            _direct_try = True
            dlog("chat", "stream via tunnel gave no response; retrying direct once", "WARN")
            continue
        if status == 0 and cfg["egress"].get("backend") not in (None, "none"):
            try:
                proc.kill()
            except Exception:
                pass
            _tries += 1
            dlog("chat", f"stream connect failed (status=0) try={_tries} -> tunnel repair", "WARN")
            if _tries == 1:
                continue
            rot = {"ok": False}
            if auto_rotate_allowed(cfg):
                rot = rotate_identity(cfg)
                if not rot.get("ok") and "already in progress" in str(rot.get("error", "")):
                    for _ in range(40):
                        if not _rotate_lock.locked():
                            break
                        _t.sleep(0.5)
                    rot = {"ok": True}
            else:
                dlog("chat", "tunnel down but auto-rotate is paused", "WARN")
            if rot.get("ok") and _tries <= 3:
                continue
            # Still down: use the other free pool (Kilo Free goes direct, no tunnel needed)
            fb = fallback_provider(cfg, exclude=provider)
            if fb and not _switched and not _provider_uses_warp(fb):
                _switched = True
                fb_body = dict(body)
                fb_body["model"] = (fb.get("models") or ["kilo-auto/free"])[0]
                dlog("chat", f"tunnel down; falling back to {fb['name']} direct")
                return proxy_chat_stream(handler, fb, fb_body, cfg, transform=transform)
            handler.send_json({"error": {"message": "Provider connection failed via tunnel"}}, status=502)
            return
        if status >= 400:
            data = proc.stdout.read() if proc.stdout else b""
            proc.wait()
            _ra = 0
            _rm = re.search(rb"(?im)^retry-after:\s*(\d+)", head)
            if _rm:
                _ra = int(_rm.group(1))
            _is_free_limit = detect_limit_error(status, data.decode("utf-8", "replace"))
            dlog("provider", f"stream provider refused status={status} retryAfter={_ra}s provider={provider['name']}", "WARN")
            if status == 429:
                _note_pool_cooldown(provider.get("name", "?"), _ra)
            if _is_kilo(provider) and status in _KILO_RETRY_STATUSES and _mi + 1 < len(chain):
                _mi += 1
                dlog("pool", f"Kilo model {body.get('model')} refused status={status}; trying {chain[_mi]}", "WARN")
                body["model"] = chain[_mi]
                payload = json.dumps(body)
                continue
            if _is_free_limit:
                fb = fallback_provider(cfg, exclude=provider)
                if fb and not _switched:
                    _switched = True
                    dlog("provider", f"free pool {provider['name']} refused; switching to {fb['name']} (no rotation burned)")
                    fb_body = dict(body)
                    fb_body["model"] = (fb.get("models") or ["kilo-auto/free"])[0]
                    return proxy_chat_stream(handler, fb, fb_body, cfg, transform=transform)
                if not retried and auto_rotate_allowed(cfg):
                    retried = True
                    if _ra and _ra <= 150:
                        dlog("provider", f"retry-after {_ra}s is short: waiting instead of rotating")
                        _t.sleep(_ra + 2)
                    elif rotate_identity(cfg).get("ok") and cfg["egress"].get("resumeAfterRotation", True):
                        dlog("provider", "rotated tunnel after limit; retrying request")
                        continue
            elif status == 0 and _ra == 0:
                pass
            try:
                handler.send_response(status)
                handler.send_header("Content-Type", ctype)
                handler.send_header("Access-Control-Allow-Origin", "*")
                handler.send_header("Content-Length", str(len(data)))
                handler.end_headers()
                handler.wfile.write(data)
                handler.wfile.flush()
            except Exception:
                pass
            dlog("provider", f"stream resp status={status} bytes={len(data)}", "WARN")
            return
        # success: relay body incrementally as chunked HTTP/1.1 (fetch needs framing for streams)
        try:
            handler.send_response(status)
            handler.send_header("Content-Type", ctype)
            handler.send_header("Cache-Control", "no-cache")
            handler.send_header("X-Accel-Buffering", "no")
            handler.send_header("Access-Control-Allow-Origin", "*")
            handler.send_header("Transfer-Encoding", "chunked")
            handler.end_headers()
            cw = _ChunkWriter(handler.wfile)
            try:
                if transform:
                    _relay_responses_stream(proc.stdout, _Shim(cw), body.get("model"))
                    try:
                        proc.wait(timeout=10)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
                    log_activity({"time": now_iso(), "token": body.get("_tokenName", "?"), "model": body.get("model", "?"),
                                  "provider": provider["name"], "status": status, "stream": True})
                    return
                out = proc.stdout
                _total = 0
                while True:
                    chunk = out.read1(4096) if hasattr(out, "read1") else out.read(4096)
                    if not chunk:
                        break
                    _total += len(chunk)
                    cw.write(chunk)
                    cw.flush()
                dlog("provider", f"stream relay done status={status} bytes={_total}")
            finally:
                cw.end()
                try:
                    handler.close_connection = True
                except Exception:
                    pass
        except (BrokenPipeError, ConnectionResetError):
            try:
                proc.kill()
            except Exception:
                pass
        try:
            proc.wait(timeout=10)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        log_activity({"time": now_iso(), "token": body.get("_tokenName", "?"), "model": body.get("model", "?"),
                      "provider": provider["name"], "status": status, "stream": True})
        return


# --------------------------------------------------------------------------
# HTML dashboard
# --------------------------------------------------------------------------
HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PocketPool</title>
<style>
  :root{--bg:#0f1420;--card:#171e2e;--line:#263149;--txt:#e8edf7;--mut:#93a0b8;--acc:#4f8cff;--ok:#3ecf8e;--err:#ff5c7a;}
  *{box-sizing:border-box}
  body{margin:0;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:var(--bg);color:var(--txt);line-height:1.5}
  .wrap{max-width:980px;margin:0 auto;padding:16px}
  header{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:16px}
  header h1{font-size:20px;margin:0}
  .pill{font-size:12px;background:var(--card);border:1px solid var(--line);padding:4px 10px;border-radius:999px;color:var(--mut)}
  .tabs{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:16px}
  .tab{padding:8px 14px;border-radius:10px;border:1px solid var(--line);background:var(--card);color:var(--mut);cursor:pointer;font-size:14px}
  .tab.active{background:var(--acc);color:#fff;border-color:var(--acc)}
  .card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px;margin-bottom:14px}
  .card h2{font-size:15px;margin:0 0 10px}
  .muted{color:var(--mut);font-size:13px}
  .row{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
  input,select{background:#0f1524;border:1px solid var(--line);color:var(--txt);border-radius:8px;padding:8px 10px;font-size:14px;width:100%}
  label{font-size:12px;color:var(--mut);display:block;margin:8px 0 4px}
  button{background:var(--acc);color:#fff;border:0;border-radius:8px;padding:9px 14px;font-size:14px;cursor:pointer}
  button.ghost{background:transparent;border:1px solid var(--line);color:var(--txt)}
  button.danger{background:var(--err)}
  button.ok{background:var(--ok);color:#04210f}
  table{width:100%;border-collapse:collapse;font-size:13px}
  th,td{text-align:left;padding:8px;border-bottom:1px solid var(--line);vertical-align:top}
  th{color:var(--mut);font-weight:600}
  code{background:#0f1524;border:1px solid var(--line);padding:2px 6px;border-radius:6px;font-size:12px;word-break:break-all}
  .grid2{display:grid;grid-template-columns:1fr 1fr;gap:12px}
  @media(max-width:640px){.grid2{grid-template-columns:1fr}}
  .hidden{display:none}
  .kv{display:flex;gap:8px;flex-wrap:wrap}
  .kv .item{background:#0f1524;border:1px solid var(--line);border-radius:10px;padding:10px 12px;min-width:130px}
  .kv .item b{display:block;font-size:18px}
  .kv .item span{font-size:12px;color:var(--mut)}
  .toast{position:fixed;bottom:16px;left:50%;transform:translateX(-50%);background:var(--ok);color:#04210f;padding:10px 16px;border-radius:10px;font-size:14px;opacity:0;transition:.3s;z-index:50}
  .toast.show{opacity:1}
  .small{font-size:12px}
  .switch{display:flex;align-items:center;gap:8px}
  .switch input{width:auto}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>PocketPool</h1>
    <span class="pill" id="pillUrl">—</span>
    <span class="pill" id="pillVer">v__VERSION__</span>
  </header>

  <div class="tabs">
    <div class="tab active" data-tab="dash">Dashboard</div>
    <div class="tab" data-tab="egress">Network</div>
    <div class="tab" data-tab="tokens">API Keys</div>
    <div class="tab" data-tab="settings">Settings</div>
  </div>

  <section id="tab-dash">
    <div class="card">
      <h2>Overview</h2>
      <div class="kv">
        <div class="item"><b id="stTokens">0</b><span>API Keys active</span></div>
        <div class="item"><b id="stBackend">—</b><span>Egress backend</span></div>
        <div class="item"><b id="stRot">0</b><span>Rotations this hour</span></div>
        <div class="item"><b id="stPort">—</b><span>Port</span></div>
      </div>
      <p class="muted" style="margin-top:12px">Pools: <b>OpenCode Free</b> (big-pickle, deepseek-v4.1-flash-free) and fallback <b>Kilo Free</b> (kilo-auto/free) — both keyless, 100% free.</p>
      <p>Point your phone CLI to:</p>
      <p><code id="epUrl">http://localhost:8080/v1</code> <button class="ghost small" onclick="copyText(document.getElementById('epUrl').textContent)">Copy</button></p>
    </div>
    <div class="card">
      <h2>Free pools</h2>
      <p class="muted small">Both pools are keyless. When the OpenCode shared pool refuses (429 FreeUsageLimitError), PocketPool automatically asks Kilo Free instead — no WARP rotation is burned for a shared pool that is simply empty.</p>
      <div class="row"><button class="ghost" onclick="doPools()">Check pools now</button><span id="poolsResult" class="muted small"></span></div>
      <div id="poolsBox" style="margin-top:10px"></div>
    </div>
    <div class="card">
      <h2>Recent activity</h2>
      <table id="tblActivity"><thead><tr><th>Time</th><th>Key</th><th>Model</th><th>Provider</th><th>Status</th></tr></thead><tbody></tbody></table>
    </div>
  </section>

  <section id="tab-egress" class="hidden">
    <div class="card">
      <h2>Network &amp; Routing</h2>
      <p class="muted small">Route requests through WARP/Tor for stable connections. Rotating the network identity keeps connections reliable.</p>
      <p class="muted small"><b>Reset</b> = clear local usage counters. <b>Rotate</b> = switch to a new network identity (new IP). <b>Reset counters + rotate IP</b> = do both.</p>
      <div class="row" style="margin-top:10px">
        <button class="ok" onclick="doResetRotate()">Reset counters + rotate IP</button>
        <button class="ghost" onclick="doRotate()">Rotate IP only</button>
        <button class="ghost" onclick="doProbe()">Test connection</button>
        <button class="ghost" onclick="refreshEgress()">Refresh</button>
        <span id="probeResult" class="muted small"></span>
      </div>
      <p id="egressResult" class="muted small"></p>
    </div>
    <div class="card">
      <h2>Egress status</h2>
      <div class="kv">
        <div class="item"><b id="egBackend">—</b><span>Backend</span></div>
        <div class="item"><b id="egIdentity">—</b><span>Identity</span></div>
        <div class="item"><b id="egExitIp">—</b><span>Exit IP</span></div>
        <div class="item"><b id="egCount">0</b><span>Rotations / cap</span></div>
        <div class="item"><b id="egBurned">0</b><span>Burned IPs</span></div>
        <div class="item"><b id="egRequests">0</b><span>Requests</span></div>
      </div>
    </div>
    <div class="card">
      <h2>Egress settings</h2>
      <div class="grid2">
        <div><label>Backend</label>
          <select id="eBackend">
            <option value="warp">warp (wgcf)</option>
            <option value="external">external (other server)</option>
            <option value="tor">tor</option>
            <option value="none">none (counter reset only)</option>
          </select>
        </div>
        <div><label>Rotation mode</label>
          <select id="eMode"><option value="auto">auto (on limit)</option><option value="manual">manual (button)</option></select>
        </div>
        <div><label>Rotation cap / hour</label><input id="eCap" type="number" value="30"></div>
        <div><label>wgcf binary</label><input id="eWgcf" placeholder="wgcf"></div>
        <div><label>External server URL (backend=external)</label><input id="eLarp" placeholder="http://127.0.0.1:4096"></div>
      </div>
      <div class="row" style="margin-top:10px">
        <span class="switch"><input type="checkbox" id="eAuto"><label for="eAuto" style="margin:0">Auto-rotate on limit</label></span>
        <span class="switch"><input type="checkbox" id="eResume"><label for="eResume" style="margin:0">Retry after rotate</label></span>
        <span class="switch"><input type="checkbox" id="ePause"><label for="ePause" style="margin:0">Pause auto-rotate for 30 min (debugging)</label></span>
      </div>
      <div class="row" style="margin-top:12px"><button onclick="saveEgressConfig()">Save egress</button></div>
    </div>
    <div class="card">
      <h2>Connection self-test</h2>
      <p class="muted small">Tries combinations of transport (curl / impersonate), route (warp/direct), IPv6 and client headers until one returns HTTP 200, then applies it automatically.</p>
      <button onclick="doSelftest()">Run self-test</button>
      <pre id="stPre" style="background:#0f1524;border:1px solid var(--line);border-radius:8px;padding:10px;font-size:11px;overflow:auto;max-height:300px;white-space:pre-wrap;margin-top:10px">No results yet.</pre>
    </div>
    <div class="card">
      <h2>Debug log</h2>
      <div class="row"><button class="ghost" onclick="doDebug()">Refresh debug</button><button class="danger" onclick="clearDebug()">Clear log</button></div>
      <pre id="dbgPre" style="background:#0f1524;border:1px solid var(--line);border-radius:8px;padding:10px;font-size:11px;overflow:auto;max-height:300px;white-space:pre-wrap;margin-top:10px">Press Refresh debug.</pre>
    </div>
    <div class="card">
      <h2>Rotation history</h2>
      <table id="tblRot"><thead><tr><th>Time</th><th>Backend</th><th>New identity</th><th>Result</th></tr></thead><tbody></tbody></table>
    </div>
  </section>

  <section id="tab-tokens" class="hidden">
    <div class="card">
      <h2>Create API Key</h2>
      <div class="row">
        <div style="flex:1;min-width:200px"><label>Key name</label><input id="tokName" placeholder="my-phone"></div>
        <div style="align-self:flex-end"><button onclick="createToken()">+ Create API Key</button></div>
      </div>
      <div id="tokResult" class="hidden" style="margin-top:12px"><label>New API Key (shown once, copy now):</label><code id="tokValue"></code> <button class="ghost small" onclick="copyText(document.getElementById('tokValue').textContent)">Copy</button></div>
    </div>
    <div class="card">
      <h2>API Keys</h2>
      <table id="tblTokens"><thead><tr><th>Name</th><th>API Key</th><th>Created</th><th></th></tr></thead><tbody></tbody></table>
    </div>
  </section>

  <section id="tab-settings" class="hidden">
    <div class="card">
      <h2>Server settings</h2>
      <div class="grid2">
        <div><label>Host</label><input id="sHost" placeholder="0.0.0.0"></div>
        <div><label>Display name (optional, for URL)</label><input id="sName" placeholder="e.g. hpku.local"></div>
        <div><label>Port</label><input id="sPort" type="number" placeholder="8080"></div>
      </div>
      <div class="row" style="margin-top:10px">
        <span class="switch"><input type="checkbox" id="sAutoUp"><label for="sAutoUp" style="margin:0">Auto-update on start (git pull)</label></span>
        <button class="ghost" onclick="doUpdate()">Update now</button>
        <button class="ghost" onclick="doRestart()">Restart server</button>
        <span id="updResult" class="muted small"></span>
      </div>
      <div class="row" style="margin-top:12px"><button onclick="saveSettings()">Save</button><span class="muted small">Restart server to change port.</span></div>
    </div>
    <div class="card">
      <h2>How to connect your phone CLI</h2>
      <p class="muted small">1. Run the server. 2. Create an API Key. 3. In your phone CLI: base URL <code id="epUrl2">http://localhost:8080/v1</code>, API key = the key. 4. Network tab: backend warp + auto-rotate.</p>
    </div>
  </section>
</div>

<div class="toast" id="toast"></div>

<script>
let CFG=null;
const $=s=>document.querySelector(s);
function toast(m,ok=true){const t=$("#toast");t.textContent=m;t.style.background=ok?"var(--ok)":"var(--err)";t.style.color=ok?"#04210f":"#fff";t.classList.add("show");setTimeout(()=>t.classList.remove("show"),2600);}
async function api(path,opts={}){const r=await fetch(path,{headers:{"Content-Type":"application/json"},...opts});if(!r.ok){let e=await r.json().catch(()=>({error:{message:r.statusText}}));throw new Error(e.error?.message||r.statusText);}return r.json();}
function fmtTime(iso){try{return new Date(iso).toLocaleTimeString();}catch{return iso||"—";}}

async function doPools(){
  const box=$("#poolsBox"),msg=$("#poolsResult");msg.textContent="Probing...";
  try{
    const r=await api("/api/pools");box.innerHTML="";
    r.pools.forEach(p=>{
      const live=p.live||{};const ok=live.ok===true;
      const d=document.createElement("div");d.className="item";d.style.cssText="background:#0f1524;border:1px solid var(--line);border-radius:10px;padding:10px 12px;margin-bottom:8px";
      const tag=p.fallback?"fallback":"primary";
      let txt=`<b>${p.name}</b> <span class="muted small">(${tag})</span><br>`;
      if(p.coolingDown){txt+=`<span class="muted small"> (cooling down until ${new Date(p.cooldownEndsAt).toLocaleTimeString()})</span><br>`;}
      if(live.status===undefined){txt+=`<span class="muted small">not probed</span>`;}
      else if(ok){txt+=`<span style="color:var(--ok)">● OK ${live.ms}ms</span> <span class="muted small">model: ${(live.resolvedModel||p.models[0]||"").slice(0,60)}</span>`;}
      else{txt+=`<span style="color:var(--err)">● ${live.error||"failed"}</span>`;if(live.retryAfter){txt+=` <span class="muted small">(reset in ${Math.round(live.retryAfter/60)} min)</span>`;}}
      d.innerHTML=txt;box.appendChild(d);
    });
    msg.textContent="checked "+fmtTime(r.checkedAt);
  }catch(e){msg.textContent="error: "+e.message;}
}
async function refresh(){
  CFG=await api("/api/config");const st=await api("/api/status");
  $("#pillUrl").textContent=st.url;$("#stTokens").textContent=CFG.tokens.length;$("#stPort").textContent=CFG.settings.port;
  const hn=(CFG.settings.displayName||"").trim()||"localhost";$("#epUrl").textContent="http://"+hn+":"+st.port+"/v1";$("#epUrl2").textContent=$("#epUrl").textContent;$("#sName").value=CFG.settings.displayName||"";$("#sAutoUp").checked=CFG.settings.autoUpdate!==false;
  renderTokens();renderActivity(st.activity||[]);await refreshEgress();
}
async function refreshEgress(){
  const EG=await api("/api/egress");const e=EG.egress||{},s=EG.state||{};
  $("#stBackend").textContent=e.backend||"—";$("#stRot").textContent=(s.hourlyCount||0)+"/"+(e.maxRotationsPerHour||30);
  $("#egBackend").textContent=e.backend||"—";$("#egIdentity").textContent=(s.currentIdentity||"—").slice(0,18);
  $("#egExitIp").textContent=s.currentExitIp||EG.currentPublicIp||"—";$("#egCount").textContent=(s.hourlyCount||0)+" / "+(e.maxRotationsPerHour||30);
  $("#egBurned").textContent=(s.burnedIps||[]).length;$("#egRequests").textContent=(s.usage?.requests||0);
  $("#eBackend").value=e.backend||"warp";$("#eMode").value=e.rotateMode||"auto";$("#eCap").value=e.maxRotationsPerHour||30;$("#eWgcf").value=e.wgcfBin||"wgcf";$("#eLarp").value=e.externalServerUrl||"";
  $("#eAuto").checked=!!e.autoRotate;$("#eResume").checked=!!e.resumeAfterRotation;$("#ePause").checked=!!EG.autoRotatePaused;
  const tr=$("#tblRot tbody");tr.innerHTML="";(s.rotations||[]).slice().reverse().slice(0,30).forEach(r=>{const row=document.createElement("tr");row.innerHTML=`<td>${fmtTime(r.time)}</td><td>${r.backend}</td><td><code>${(r.newIdentity||"—").slice(0,24)}</code></td><td>${r.outcome}${r.error?" — "+r.error:""}</td>`;tr.appendChild(row);});
}
function copyText(s){if(navigator.clipboard&&navigator.clipboard.writeText){navigator.clipboard.writeText(s).then(()=>toast("Copied to clipboard")).catch(()=>fallbackCopy(s));}else fallbackCopy(s);}
function fallbackCopy(s){const ta=document.createElement("textarea");ta.value=s;document.body.appendChild(ta);ta.select();try{document.execCommand("copy");toast("Copied");}catch(e){toast("Copy failed",false);}ta.remove();}
function maskTok(t){return t.length>14?t.slice(0,10)+"…"+t.slice(-4):t;}
function renderTokens(){const tb=$("#tblTokens tbody");tb.innerHTML="";CFG.tokens.forEach(t=>{const tr=document.createElement("tr");tr.innerHTML=`<td>${t.name}</td><td><code>${maskTok(t.token)}</code> <button class="ghost small" onclick="copyText('${t.token}')">Copy</button></td><td>${fmtTime(t.createdAt)}</td><td><button class="danger small" onclick="revokeToken('${t.id}')">Delete</button></td>`;tb.appendChild(tr);});}
function renderActivity(rows){const tb=$("#tblActivity tbody");tb.innerHTML="";rows.slice().reverse().slice(0,20).forEach(a=>{const tr=document.createElement("tr");tr.innerHTML=`<td>${fmtTime(a.time)}</td><td>${a.token}</td><td>${a.model}</td><td>${a.provider}</td><td>${a.status}</td>`;tb.appendChild(tr);});}

async function createToken(){const name=$("#tokName").value.trim()||"token";const r=await api("/api/tokens",{method:"POST",body:JSON.stringify({name})});$("#tokValue").textContent=r.token;$("#tokResult").classList.remove("hidden");$("#tokName").value="";toast("API Key created");refresh();}
async function revokeToken(id){if(!confirm("Delete this API Key?"))return;await api("/api/tokens?id="+id,{method:"DELETE"});toast("API Key deleted");refresh();}
async function doRestart(){if(!confirm("Restart server now?"))return;try{await api("/api/restart",{method:"POST",body:JSON.stringify({})});toast("Restarting...");setTimeout(()=>location.reload(),2500);}catch(e){toast("Restart: "+e.message,false);}}
async function doUpdate(){$("#updResult").textContent="Updating...";try{const r=await api("/api/update",{method:"POST",body:JSON.stringify({})});$("#updResult").textContent=r.ok?(r.changed?("OK "+r.before+"→"+r.after):"up to date"):("Failed: "+(r.output||r.error||"").slice(0,120));toast(r.ok?"Update OK":"Update failed",r.ok);if(r.changed)setTimeout(()=>location.reload(),1500);}catch(e){$("#updResult").textContent="Failed: "+e.message;}}
async function doProbe(){$("#probeResult").textContent="Probing...";try{const r=await api("/api/probe");$("#probeResult").textContent=`backend=${r.backend} · ip=${r.ip} · warpRunning=${r.wireproxyRunning}`;}catch(e){$("#probeResult").textContent="Failed: "+e.message;}}
async function saveSettings(){CFG.settings.host=$("#sHost").value.trim()||"0.0.0.0";CFG.settings.port=parseInt($("#sPort").value)||8080;CFG.settings.displayName=$("#sName").value.trim();CFG.settings.autoUpdate=$("#sAutoUp").checked;await api("/api/config",{method:"POST",body:JSON.stringify(CFG)});toast("Saved (restart to change port)");refresh();}
async function saveEgressConfig(){CFG.egress={backend:$("#eBackend").value,rotateMode:$("#eMode").value,autoRotate:$("#eAuto").checked,resumeAfterRotation:$("#eResume").checked,maxRotationsPerHour:parseInt($("#eCap").value)||30,wgcfBin:$("#eWgcf").value.trim()||"wgcf",externalServerUrl:$("#eLarp").value.trim()};await api("/api/config",{method:"POST",body:JSON.stringify(CFG)});if($("#ePause").checked){await api("/api/egress/pause",{method:"POST",body:JSON.stringify({minutes:30})});}else{await api("/api/egress/resume",{method:"POST",body:JSON.stringify({})});}toast("Egress saved");refreshEgress();}
async function doResetRotate(){if(!confirm("Reset counters + rotate now? (uses this hour's rotation quota)"))return;$("#egressResult").textContent="Reset & rotate...";try{const r=await api("/api/reset",{method:"POST",body:JSON.stringify({})});$("#egressResult").innerHTML="Counters reset. Rotation: <b>"+(r.rotation?.ok?"OK":"FAILED")+"</b> — "+(r.rotation?.identity||r.rotation?.error||"")+" | Exit IP: "+(r.rotation?.state?.currentExitIp||"—");toast("Reset & rotate done");refreshEgress();}catch(e){$("#egressResult").textContent="Failed: "+e.message;}}
async function doRotate(){if(!confirm("Rotate now? (uses this hour's rotation quota)"))return;$("#egressResult").textContent="Rotate...";try{const r=await api("/api/egress/rotate",{method:"POST",body:JSON.stringify({})});$("#egressResult").innerHTML="Rotate: <b>"+(r.ok?"OK":"FAILED")+"</b> — "+(r.identity||r.error||"");toast("Rotation done");refreshEgress();}catch(e){$("#egressResult").textContent="Failed: "+e.message;}}

async function doSelftest(){const pre=$("#stPre");pre.textContent="Starting self-test (takes 1-3 min)...";try{await api("/api/selftest?run=1");}catch(e){}const iv=setInterval(async()=>{try{const r=await api("/api/selftest");pre.textContent=JSON.stringify(r,null,1);if(!r.running)clearInterval(iv);}catch(e){}},5000);}
async function doDebug(){$("#dbgPre").textContent="Loading...";try{const r=await api("/api/debug");$("#dbgPre").textContent=(r.log||[]).join("\n")||"(empty log)";}catch(e){$("#dbgPre").textContent="Failed: "+e.message;}}
async function clearDebug(){if(!confirm("Clear debug log?"))return;await api("/api/debug/clear",{method:"POST",body:JSON.stringify({})});doDebug();}
document.querySelectorAll(".tab").forEach(t=>{t.onclick=()=>{document.querySelectorAll(".tab").forEach(x=>x.classList.remove("active"));t.classList.add("active");["dash","egress","tokens","settings"].forEach(n=>{$("#tab-"+n).classList.toggle("hidden",n!==t.dataset.tab);});};});
refresh().catch(e=>toast("Failed to load: "+e.message,false));
setInterval(refresh,15000);
</script>
</body>
</html>"""


# --------------------------------------------------------------------------
# HTTP handler
# --------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = f"{BRAND}/{VERSION}"
    protocol_version = "HTTP/1.1"
    # keep-alive is useful for the dashboard; stream handlers set close after their body

    def log_message(self, fmt, *args):
        sys.stderr.write(f"[{now_iso()}] {self.address_string()} {fmt % args}\n")

    def send_json(self, obj, status=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data)

    def send_html(self, html, status=200):
        data = html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_body(self):
        if getattr(self, "_body_bytes", None) is None:
            length = int(self.headers.get("Content-Length", 0) or 0)
            self._body_bytes = self.rfile.read(length) if length else b"{}"
        return self._body_bytes

    def read_json(self):
        try:
            return json.loads(self._read_body() or b"{}")
        except Exception:
            return {}

    def auth_token(self):
        auth = self.headers.get("Authorization", "")
        m = re.match(r"Bearer\s+(.+)", auth.strip())
        return m.group(1).strip() if m else None

    def require_token(self):
        tok = self.auth_token()
        cfg = load_config()
        if not tok:
            return None, {"error": {"message": "Missing 'Authorization: Bearer <api-key>'"}}
        for t in cfg["tokens"]:
            if t["token"] == tok:
                return t, None
        return None, {"error": {"message": "Invalid API key"}}

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,DELETE,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type,Authorization")
        self.end_headers()

    def _fail(self, ex):
        dlog("http", f"{self.command} {self.path} crashed: {type(ex).__name__}: {ex}", "ERROR")
        try:
            self.send_json({"error": {"message": f"Internal error: {type(ex).__name__}: {ex}",
                                      "type": "server_error"}}, status=500)
        except Exception:
            pass

    def do_GET(self):
        try:
            return self._do_get()
        except Exception as ex:
            self._fail(ex)

    def do_POST(self):
        try:
            return self._do_post()
        except Exception as ex:
            self._fail(ex)

    def _do_get(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            return self.send_html(HTML.replace("__VERSION__", VERSION))
        if path == "/api/status":
            cfg = load_config()
            up = datetime.now(timezone.utc) - _started_at
            mins, secs = divmod(int(up.total_seconds()), 60)
            bh, bp = self.server.server_address[0], self.server.server_address[1]
            shown = "localhost" if bh in ("0.0.0.0", "") else bh
            return self.send_json({"version": VERSION, "host": bh, "port": bp,
                                   "url": f"http://{BRAND_HOST}:{bp}", "ipUrl": f"http://{local_ip()}:{bp}",
                                   "localUrl": f"http://{shown}:{bp}", "uptime": f"{mins}m {secs}s",
                                   "tokens": len(cfg["tokens"]), "providers": len(cfg["providers"]),
                                   "pools": [p.get("name") for p in cfg["providers"]], "activity": _activity[-20:]})
        if path == "/api/config":
            return self.send_json(load_config())
        if path == "/api/tokens":
            return self.send_json({"tokens": load_config()["tokens"]})
        if path == "/api/egress":
            cfg = load_config()
            st = load_egress_state()
            return self.send_json({"egress": cfg["egress"], "state": st,
                                   "autoRotatePaused": auto_rotate_paused(),
                                   "pausedUntil": (datetime.fromtimestamp(_paused_until(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                                                   if auto_rotate_paused() else ""),
                                   "currentPublicIp": st.get("currentExitIp") or probe_exit_ip()})
        if path == "/api/pools":
            return self.send_json(pool_status(load_config()))
        if path == "/api/egress/history":
            st = load_egress_state()
            return self.send_json({"rotations": st.get("rotations", []), "burnedIps": st.get("burnedIps", [])})
        if path == "/api/selftest":
            qs = parse_qs(urlparse(self.path).query)
            if qs.get("run"):
                threading.Thread(target=run_selftest, args=(load_config(),), daemon=True).start()
                return self.send_json({"started": True})
            return self.send_json(_selftest)
        if path == "/api/debug":
            cfg = load_config()
            diag = build_diagnostics(cfg)
            diag["logFile"] = str(DEBUG_FILE)
            diag["log"] = list(_debug_mem[-250:])
            return self.send_json(diag)
        if path == "/api/probe":
            cfg = load_config()
            diag = build_diagnostics(cfg)
            diag["wgcfFound"] = bool(diag["wgcf"])
            diag["wireproxyFound"] = bool(diag["wireproxyBin"])
            diag["wireproxyLog"] = " | ".join(diag.get("wireproxyLogTail", [])[-3:])
            return self.send_json(diag)
        if path == "/v1/models":
            cfg = load_config()
            models = []
            for p in cfg["providers"]:
                for m in p.get("models", []):
                    models.append({"id": m, "owned_by": p["name"]})
            return self.send_json({"object": "list", "data": models})
        self.send_json({"error": {"message": "Not found"}}, status=404)

    def _do_post(self):
        path = urlparse(self.path).path
        self._body_bytes = None
        # Always consume the request body first: an early 401/404 reply otherwise leaves
        # bytes in the socket and corrupts the next request on a keep-alive connection.
        self._read_body()
        if path == "/api/tokens":
            body = self.read_json()
            cfg = load_config()
            with _lock:
                tok = {"id": gen_id(), "token": gen_token(), "name": body.get("name") or "token", "createdAt": now_iso()}
                cfg["tokens"].append(tok)
                save_config()
            return self.send_json(tok, status=201)
        if path == "/api/config":
            body = self.read_json()
            with _lock:
                global _config
                _config = body
                if "egress" not in _config:
                    _config["egress"] = dict(DEFAULT_CONFIG["egress"])
                save_config()
            return self.send_json({"ok": True})
        if path == "/api/test":
            body = self.read_json()
            cfg = load_config()
            p = find_provider(cfg, body.get("name")) or default_provider(cfg)
            if not p:
                return self.send_json({"error": {"message": "Provider not found"}}, status=404)
            test_body = {"model": body.get("model") or (p.get("models") or ["test"])[0],
                         "messages": [{"role": "user", "content": "Reply with a single word: OK"}], "max_tokens": 20}
            try:
                _st, _ct, _raw = call_provider(p, test_body)
                data = json.loads(_raw.decode("utf-8", "replace"))
                reply = ""
                try:
                    _m = data["choices"][0]["message"]
                    reply = _m.get("content") or _m.get("reasoning") or ""
                except Exception:
                    reply = str(data)[:200]
                return self.send_json({"ok": _st == 200, "provider": p["name"], "status": _st,
                                       "reply": (reply or "").strip(),
                                       "error": None if _st == 200 else (str(data.get("error", data))[:200])})
            except Exception as e:
                return self.send_json({"ok": False, "error": str(e)}, status=502)
        if path == "/api/debug/clear":
            with _debug_lock:
                _debug_mem.clear()
            try:
                DEBUG_FILE.write_text("", encoding="utf-8")
            except Exception:
                pass
            dlog("debug", "log cleared")
            return self.send_json({"ok": True})
        if path == "/api/reset":
            cfg = load_config()
            return self.send_json(reset_and_rotate(cfg, self.read_json().get("backend")))
        if path == "/api/egress/pause":
            body = self.read_json()
            return self.send_json({"ok": True, **pause_auto_rotate(body.get("minutes", 30))})
        if path == "/api/egress/resume":
            resume_auto_rotate()
            dlog("rotate", "auto-rotate resumed")
            return self.send_json({"ok": True, "paused": False})
        if path == "/api/egress/rotate":
            cfg = load_config()
            res = rotate_identity(cfg, self.read_json().get("backend"))
            return self.send_json(res, status=200 if res.get("ok") else 500)
        if path == "/api/update":
            return self.send_json(update_project())
        if path == "/api/restart":
            def _restart():
                import time as _t
                _t.sleep(0.5)
                os.execv(sys.executable, [sys.executable, os.path.abspath(__file__)] + sys.argv[1:])
            threading.Thread(target=_restart, daemon=True).start()
            return self.send_json({"ok": True, "note": "restarting..."})
        if path == "/v1/responses":
            tok, err = self.require_token()
            if err:
                return self.send_json(err, status=401)
            rbody = self.read_json()
            return handle_responses(self, rbody, tok["name"])
        if path == "/v1/chat/completions":
            tok, err = self.require_token()
            if err:
                return self.send_json(err, status=401)
            body = self.read_json()
            body["_tokenName"] = tok["name"]
            return proxy_chat(self, body)
        self.send_json({"error": {"message": "Not found"}}, status=404)

    def do_DELETE(self):
        u = urlparse(self.path)
        if u.path == "/api/tokens":
            tid = parse_qs(u.query).get("id", [None])[0]
            if not tid:
                return self.send_json({"error": {"message": "Missing ?id="}}, status=400)
            cfg = load_config()
            with _lock:
                before = len(cfg["tokens"])
                cfg["tokens"] = [t for t in cfg["tokens"] if t["id"] != tid]
                save_config()
                removed = before != len(cfg["tokens"])
            if not removed:
                return self.send_json({"error": {"message": "Key not found"}}, status=404)
            return self.send_json({"ok": True})
        self.send_json({"error": {"message": "Not found"}}, status=404)


def main():
    import argparse
    ap = argparse.ArgumentParser(description="PocketPool — OpenCode Free server")
    ap.add_argument("--host", default=None)
    ap.add_argument("--port", type=int, default=None)
    args = ap.parse_args()

    cfg = load_config()
    global _transport_override, _force_ipv6, _header_profile
    _tb = cfg["egress"].get("transportBinary") or ""
    if _tb and os.path.exists(_tb):
        _transport_override = _tb
    _force_ipv6 = cfg["egress"].get("forceIpv6", True)
    _header_profile = cfg["egress"].get("headerProfile", "opencode")
    if cfg["settings"].get("autoUpdate", True):
        u = update_project()
        if u.get("ok") and u.get("changed"):
            print(f"  [update] {u['before']} -> {u['after']}")
    if cfg["egress"].get("backend", "warp") == "warp":
        live = _find_live_wireproxy(cfg)
        if live:
            # reuse the tunnel from the previous run: no WARP registration, no IP change
            _wireproxy.update(proc=None, proxy_url=live, adopted=True)
            dlog("warp", f"reusing live tunnel {live}; warm-up rotation skipped")
            healthy = True
        else:
            healthy = False
        if not healthy:
            kill_stale_wireproxy(cfg)
            threading.Thread(target=lambda: rotate_identity(cfg, "warp"), daemon=True).start()  # cold start only
        threading.Thread(target=_watchdog_loop, args=(cfg,), daemon=True).start()
    host = args.host or cfg["settings"].get("host", "0.0.0.0")
    port = args.port or cfg["settings"].get("port", 8080)
    httpd = ThreadingHTTPServer((host, port), Handler)
    ip = local_ip()

    print("=" * 58)
    print(f"  {BRAND}  v" + VERSION)
    print("=" * 58)
    print(f"  Dashboard : http://{BRAND_HOST}:{port}  (same as http://{ip}:{port})")
    print(f"  API CLI   : http://{BRAND_HOST}:{port}/v1")
    print(f"  Provider  : OpenCode Free  |  Backend: {cfg['egress'].get('backend')}")
    print("-" * 58)
    if cfg["tokens"]:
        print("  API Keys (use for your phone CLI):")
        for t in cfg["tokens"]:
            print(f"    - {t['name']}: {t['token']}")
    else:
        print("  No API Key yet. Create one in the dashboard (API Keys tab).")
    print("-" * 58)
    print("  Press Ctrl+C to stop.\n")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[info] Server dihentikan.")
        httpd.shutdown()


if __name__ == "__main__":
    main()
