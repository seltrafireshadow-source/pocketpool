# PocketPool

**Unlimited AI pool for your phone (Termux / Android).**

PocketPool is not LarpCode. It's an independent tool built for phones / Android that
borrows only one of LarpCode's ideas — the unlimited AI pool — and leaves the rest behind.

## What you get

- **100% free unlimited AI tokens.**
- **OpenAI-compatible API** (`/v1`) that any CLI / agent can call.
- **API Key management** — create, copy, revoke.
- **Network routing** (WARP / Tor) to keep connections stable and unlimited.
- **Auto-update** (`git pull`) — you never re-download.
- **100% local** — your keys and settings stay on your device.

## Quick start (if you already have Termux + python + git)

```bash
git clone https://github.com/seltrafireshadow-source/pocketpool.git
cd pocketpool
bash install.sh
bash start.sh
```

Then open **http://localhost:8080**.

## Full guide (from scratch, for beginners)

**Step 1 — Install Termux.** From **F-Droid** (recommended) or the Play Store. Open it.

**Step 2 — Update packages.**
```bash
pkg update -y
pkg upgrade -y
```

**Step 3 — Install tools.**
```bash
pkg install -y python git curl
```

**Step 4 — Get PocketPool.**
```bash
git clone https://github.com/seltrafireshadow-source/pocketpool.git
cd pocketpool
```

**Step 5 — Install dependencies** (python + wgcf + wireproxy):
```bash
bash install.sh
```

**Step 6 — Run.**
```bash
bash start.sh
```

**Step 7 — Open** **http://localhost:8080** in your browser.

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

## Connect your phone CLI / agent

- **Base URL:** `http://localhost:8080/v1` (or `http://<display-name-or-ip>:8080/v1`).
- **API key:** the key you create in the dashboard (tab **API Keys**).

## Update

- Button **Update now** (tab Settings) runs `git pull`.
- **Auto-update on start** (toggle in Settings) pulls updates each start.

## Files

```text
server.py          # server + dashboard + routing engine (single file)
install.sh         # one-time setup: python + wgcf + wireproxy
start.sh           # run the server
.gitignore         # config.json & egress-state.json are not committed
```

`config.json` and `egress-state.json` are created automatically and are git-ignored.
