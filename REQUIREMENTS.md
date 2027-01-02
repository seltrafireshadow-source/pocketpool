# PocketPool - Requirements & Tools

Everything runs on the phone (Termux / Android). No PC, no paid provider, no account.

## Runtime

| Item | Required | Notes |
| --- | --- | --- |
| Android + Termux | yes | Tested on Android 11 (CPH2239, aarch64) |
| Python 3 | yes | 3.8+; stdlib only (`server.py` has no pip packages) |
| `git` | yes | used by the in-app Update button and auto-update (`git pull --ff-only`) |
| `curl` | yes | plain `curl` is the last-resort HTTP transport |
| `proot` | yes | runs the Go binaries below with a working `/etc/resolv.conf` bind (Android seccomp blocks them directly) |
| `ca-certificates` | yes | TLS trust for plain `curl` |
| `libc++` (`libc++_shared.so`) | with curl-impersonate | required by the Android curl-impersonate binary |
| `procps` (`pgrep`, `pkill`) | recommended | find/stop an old wireproxy; without it the tunnel is still reused by probing the port |
| `termux-wake-lock` | optional | keeps the CPU awake while the screen is off (used by `start.sh`) |

Install the base packages once:

```bash
pkg update -y
pkg install -y python git curl proot ca-certificates libc++ procps
```

## Network tools

`install.sh` downloads these into `~/.local/bin` (on `PATH` via `start.sh`).

| Tool | Purpose | Default / config key | Source |
| --- | --- | --- | --- |
| `curl-impersonate` | browser TLS fingerprint (Chrome 151) for provider requests | `egress.transportBinary` (empty = auto: `curl-impersonate`, `curl_chrome151`, plain `curl`) | `lexiforest/curl-impersonate` v2.5.0, Android aarch64 |
| `wgcf` | registers a free Cloudflare WARP identity | `egress.wgcfBin` = `wgcf` | `ViRb3/wgcf` v2.3.1 `linux_arm64` |
| `wireproxy` | turns the WARP profile into a local HTTP proxy (exit IP) | `egress.wireproxyBin` = `wireproxy` | `windtf/wireproxy` v1.1.3 `linux_arm64` |
| `tor` | optional third egress backend | `egress.torBin` = `tor` | Termux `pkg install tor` |

Related egress settings (`config.json` -> `egress`):

| Key | Default | Meaning |
| --- | --- | --- |
| `backend` | `warp` | `warp`, `tor`, `external` or `none` |
| `autoRotate` | `true` | rotate on a free-limit error when it helps |
| `rotateMode` | `auto` | `auto` or `manual` (manual = rotate only from the dashboard / API) |
| `resumeAfterRotation` | `true` | retry the request after a rotation |
| `maxRotationsPerHour` | `30` | guard against endless WARP re-registration |
| `dataDir` | empty | default `~/.local/share/pocketpool/egress` |
| `torBin`, `wgcfBin`, `wireproxyBin` | names | change to an absolute path to use another build |
| `forceIpv6` | `true` | prefer IPv6 for the provider request |
| `headerProfile` | `opencode` | request header set; `none` sends plain headers |
| `transportBinary` | unset | absolute path to a specific curl/curl-impersonate build |

`/api/config` (GET) shows the current values, `POST /api/config` replaces the config.
The dashboard caches edit the same keys.

## Providers (keyless, free only)

| Pool | Base URL | Models | Key |
| --- | --- | --- | --- |
| OpenCode Free | `https://opencode.ai/inference/openai/v1` | `big-pickle`, `deepseek-v4.1-flash-free`, `muse-ember-1.1-free` | none |
| Kilo Free | `https://api.kilo.ai/api/gateway` | `kilo-auto/free` | none |

Kilo Free is the fallback and is also used directly while OpenCode Free is cooling down.
Do not add paid providers.

## Environment variables

| Variable | Used by | Default |
| --- | --- | --- |
| `POCKETPOOL_URL` | `check.py` | `http://127.0.0.1:8080` |
| `HOME`, `PREFIX` | `server.py` (paths) | Termux defaults |

## Endpoints (local server)

- Dashboard: `http://localhost:8080`
- API base: `http://localhost:8080/v1` (API Key via `Authorization: Bearer <token>`)
- `/v1/chat/completions`, `/v1/responses`, `/v1/models`
- `/api/status`, `/api/config`, `/api/tokens`, `/api/egress`, `/api/pools`, `/api/test`,
  `/api/selftest`, `/api/probe`, `/api/debug`, `/api/update`, `/api/restart`,
  `/api/egress/rotate`, `/api/egress/pause`, `/api/egress/resume`

## Changing a tool quickly

- Another curl build: set `egress.transportBinary` (e.g. `/data/data/com.termux/files/usr/bin/curl`).
- Another wgcf / wireproxy / tor build: set the matching `*Bin` key to an absolute path.
- Turn rotation off for debugging: `POST /api/egress/pause` with `{"minutes": 30}`; resume with
  `POST /api/egress/resume`.
- Re-run setup: `bash install.sh` (it skips tools that are already installed).
