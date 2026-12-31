# LarpCode Web — OpenCode Free (WARP Limit Reset)

Server web **satu file** untuk Termux. Pakai **cuma OpenCode Free** (tanpa API key),
dengan fitur **reset limit via WARP** meniru [LarpCode](https://github.com/Tazmyan/LarpCode).

Pool gratis opencode.ai membatasi **per IP**. Dengan merotasi identitas WARP ke
exit IP baru, limit terasa ter-reset → **"unlimited"**.

## Command (Termux)

```bash
# 1) sekali saja — pasang Python + wgcf + wireproxy
bash install.sh

# 2) jalankan server
bash start.sh
```

Lalu buka browser: **http://localhost:8080**

## Hubungkan CLI HP

1. Buka dashboard → tab **Token** → buat token → salin (`larp_...`).
2. Di CLI HP-mu (CLI OpenAI-compatible):
   - **Base URL**: `http://localhost:8080/v1` (kalau server & CLI di HP yang sama)
   - **API key**: token tadi
3. Tab **Limit & Reset** → backend `warp` → aktif **Auto-rotate**.
   Saat kena limit, server otomatis rotate WARP & retry.

## Model OpenCode Free (tanpa API key)

- `big-pickle`
- `deepseek-v4.1-flash-free`
- `beam-free`

Endpoint: `https://opencode.ai/inference/openai/v1/chat/completions`

## Backend rotasi (tab Limit & Reset)

| Backend | Cara |
| --- | --- |
| `warp` (default) | `wgcf register` → identitas/exit IP baru |
| `larpcode` | delegasi ke server LarpCode (`/_larpcode/egress/rotate`) |
| `tor` | sirkuit Tor baru |
| `none` | hanya reset counter (fallback) |

## Berkas

```text
server.py          # server + dashboard + mesin egress (satu file)
install.sh         # setup sekali: Python + wgcf
start.sh           # jalankan server
.gitignore         # config.json & egress-state.json tidak di-commit
```

`config.json` dan `egress-state.json` dibuat otomatis saat server jalan (berisi
token & riwayat rotasi) — sudah di-gitignore agar aman saat repo publik.
