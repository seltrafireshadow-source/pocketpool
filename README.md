# PocketPool

**Unlimited AI pool for your phone (Termux / Android).**

PocketPool is not LarpCode — it's a lightweight version for phones / Android that only
has the unlimited-pool feature.

## What you get

- **OpenAI-compatible API** (`/v1`) that any CLI / agent can call.
- **API Key management** — create, copy, revoke.
- **Network routing** (WARP / Tor) to keep connections stable and unlimited.
- **Auto-update** (`git pull`) — you never re-download.
- **100% local** — your keys and settings stay on your device.

## Install from scratch (Termux)

**Step 1 — Install Termux.** Install **Termux** from **F-Droid** (recommended) or the Play Store, then open it.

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

**Step 6 — Run the server.**
```bash
bash start.sh
```

**Step 7 — Open it.** In your browser go to: **http://localhost:8080**

## Run it again later (after Termux was closed)

The server stops when Termux closes. To use it again after a while:

1. Open **Termux**.
2. `cd pocketpool`  (the folder where you cloned it).
3. `bash start.sh`
4. Open **http://localhost:8080**.

That's it — your API Keys and settings are saved, so nothing is lost.

### Optional: auto-start on boot (Termux:Boot)

Install **Termux:Boot** from F-Droid, then create the file `~/.termux/boot/start-pocketpool`:
```bash
#!/data/data/com.termux/files/usr/bin/bash
cd ~/pocketpool && bash start.sh
```
Make it executable: `chmod +x ~/.termux/boot/start-pocketpool`. Now it starts by itself on boot.

## Connect your phone CLI / agent

- **Base URL:** `http://localhost:8080/v1` (or `http://<display-name-or-ip>:8080/v1`).
- **API key:** the key you create in the dashboard (tab **API Keys**).

## Update

- Button **Update now** (tab Settings) runs `git pull`.
- **Auto-update on start** (toggle in Settings) pulls updates each time the server starts.
- You never need to download again.

## Files

```text
server.py          # server + dashboard + routing engine (single file)
install.sh         # one-time setup: python + wgcf + wireproxy
start.sh           # run the server
.gitignore         # config.json & egress-state.json are not committed
```

`config.json` and `egress-state.json` are created automatically (API Keys & routing
history) and are git-ignored so the public repo stays clean.
