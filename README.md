# PocketPool

**Unlimited AI pool for your phone (Termux / Android).**

PocketPool is inspired by LarpCode. It is an independent tool built for phones / Android
that borrows only one of LarpCode's ideas - the AI usage token pool, for free.

## What you get

- **100% free unlimited AI tokens.**
- **Two keyless free pools and automatic fallback** - OpenCode Free first, then Kilo Free
  (`kilo-auto/free`) when the OpenCode shared pool is empty. No account, no API key, no bill.
- **OpenAI-compatible API** - both `/v1/chat/completions` and `/v1/responses` (streaming and
  tools included), so any CLI / agent can use it.
- **API Key management** - create, copy, revoke.
- **Network routing** (WARP / Tor) with IP rotation, only when it actually helps: a refused
  shared pool is retried on the other free pool first, so rotation quota is not wasted.
- **Reset-time awareness** - when a pool answers `Retry-After`, PocketPool shows the reset
  time and waits instead of rotating pointlessly.
- **Auto-update** (`git pull`) - you never re-download.
- **Connection self-test** and a verbose debug log for diagnosing anything.

## Quick start (if you already have Termux + python + git)

```bash
git clone https://github.com/seltrafireshadow-source/pocketpool.git
cd pocketpool
bash install.sh
bash start.sh
```

Then open **http://localhost:8080**.
Quick check (pool status + one real chat request):
```bash
python3 check.py
```

## Full guide (from scratch, for beginners)

**Step 1 - Install Termux.** From **F-Droid** (recommended) or the Play Store. Open it.

**Step 2 - Update packages.**
```bash
pkg update -y
pkg upgrade -y
```

**Step 3 - Install tools.**
```bash
pkg install -y python git curl
```

**Step 4 - Get PocketPool.**
```bash
git clone https://github.com/seltrafireshadow-source/pocketpool.git
cd pocketpool
```

**Step 5 - Install dependencies** (python + wgcf + wireproxy):
```bash
bash install.sh
```

**Step 6 - Run.**
```bash
bash start.sh
```

**Step 7 - Open** **http://localhost:8080** in your browser.

## Run it again later (after Termux was closed)

The server stops when Termux closes. To use it again:

1. Open **Termux**.
2. `cd pocketpool`
3. `bash start.sh`
4. Open **http://localhost:8080**.

Your API Keys & settings are saved, so nothing is lost.

### Optional: auto-start on boot (Termux:Boot)

Install **Termux:Boot** (F-Droid), then create `~/.termux/boot/start-pocketpool`:
```bash
#!/data/data/com.termux/files/usr/bin/bash
cd ~/pocketpool && bash start.sh
```
Make it executable: `chmod +x ~/.termux/boot/start-pocketpool`.

## The two free pools

| Pool | Endpoint | Models | Needs a key? |
| --- | --- | --- | --- |
| **OpenCode Free** (primary) | `https://opencode.ai/inference/openai/v1` | `big-pickle`, `deepseek-v4.1-flash-free`, `muse-ember-1.1-free` | no |
| **Kilo Free** (fallback) | `https://api.kilo.ai/api/gateway` | `kilo-auto/free` | no |

Both use the **shared anonymous free pool**, so they can be temporarily empty. That is not a
PocketPool limit and not a limit on your API key - it is the provider's pool state, and the
pool tells you when it resets. PocketPool handles it like this:

1. Ask **OpenCode Free** first.
2. If it refuses with a free-limit error, ask **Kilo Free** (usually answers immediately).
   PocketPool remembers the `Retry-After` value, so while OpenCode Free is cooling down the
   four model names above are routed straight to Kilo Free - no wasted request, no rotation.
3. Only if both are empty, and rotation mode is `auto`, rotate WARP and try again - and if
   the pool said `Retry-After` is short, wait for the reset instead of burning a rotation.

The **Free pools** card on the Dashboard shows each pool live: status, latency, which model
actually answered, and the reset countdown when a pool is empty.

> **Why "unlimited" still shows a rotation cap:** the cap (30/hour by default) limits **IP
> rotations**, not AI usage. AI requests are unlimited; the cap only prevents endless WARP
> re-registration.

## Connect your phone CLI / agent

- **Base URL:** `http://localhost:8080/v1` (or use your phone IP, e.g.
  `http://192.168.1.8:8080/v1`, from another device on the same Wi-Fi).
- **API key:** the key you create in the dashboard (tab **API Keys**).
- Both endpoints work: `/v1/chat/completions` and `/v1/responses`.

## Update

- Button **Update now** (tab Settings) runs `git pull`.
- **Auto-update on start** (toggle in Settings) pulls updates each start.
- Tools and their config keys are listed in `REQUIREMENTS.md` (swap curl-impersonate,
  wgcf, wireproxy or tor by pointing the matching `egress` key at another binary).

## Files

```text
server.py          # server + dashboard + routing engine (single file)
check.py           # one-command check: pools + real chat request
install.sh         # one-time setup: python + wgcf + wireproxy + curl-impersonate + libc++
start.sh           # run the server
REQUIREMENTS.md    # every tool, config key and endpoint - change a tool in one place
.gitignore         # config.json & egress-state.json are not committed
```

`config.json` and `egress-state.json` are created automatically and are git-ignored and
stay on your device.
