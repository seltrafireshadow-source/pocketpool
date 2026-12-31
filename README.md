# PocketPool

**Unlimited AI pool in your pocket.** Server web ringan satu file untuk Termux/Android
yang mengambil hanya fitur "unlimited limit pool" — tanpa fitur CLI lainnya.

Menyediakan API kompatibel-OpenAI, manajemen API Key, dan routing jaringan (WARP/Tor).

Default memakai provider **OpenCode Free** (tanpa API key).

> Inspirasi: [LarpCode](https://github.com/Tazmyan/LarpCode). PocketPool **bukan** LarpCode —
> ini versi ringkas khusus HP/Android yang hanya mengambil fitur unlimited pool.

## Command (Termux)

```bash
# sekali saja — pasang Python + wgcf + wireproxy
bash install.sh

# jalankan server
bash start.sh
```

Lalu buka browser: **http://localhost:8080**

## Fitur

| Fitur | Keterangan |
| --- | --- |
| Token API | Buat token API sebanyak yang kamu mau. |
| API kompatibel-OpenAI | `/v1/chat/completions`, `/v1/models` — CLI apa pun bisa connect. |
| Routing jaringan | Backend `warp` / `tor` / `external` / `none`. |
| Dashboard web | Konfigurasi dari browser (jalan di HP/PC). |
| Tanpa dependensi pip | Hanya stdlib Python. |

## Model default (OpenCode Free, tanpa API key)

- `big-pickle`
- `deepseek-v4.1-flash-free`
- `beam-free`

Endpoint: `https://opencode.ai/inference/openai/v1/chat/completions`

## Menghubungkan CLI HP

1. Jalankan server, buka dashboard, buat token (tab **Token**).
2. Di CLI HP-mu (CLI OpenAI-compatible apa pun):
   - **Base URL**: `http://localhost:8080/v1`
   - **API key**: token `tal_...`
3. Tab **Network**: pilih backend (default `warp`).

## Backend routing (tab Network)

| Backend | Cara kerja |
| --- | --- |
| `warp` (default) | Rotasi identitas jaringan via `wgcf` + `wireproxy`. |
| `external` | Delegasi ke server lain (`/_egress/rotate`). |
| `tor` | Sirkuit Tor baru. |
| `none` | Tanpa routing (fallback). |

## Update

Tidak perlu download ulang. Server sudah disiapkan mekanisme update:

- Tombol **Perbarui sekarang** (tab Pengaturan) → menjalankan `git pull`.
- **Auto-update** saat server start (bisa dimatikan di Pengaturan).

## Berkas

```text
server.py          # server + dashboard + mesin routing (satu file)
install.sh         # setup sekali: Python + wgcf + wireproxy
start.sh           # jalankan server
.gitignore         # config.json & egress-state.json tidak di-commit
```

`config.json` dan `egress-state.json` dibuat otomatis saat server jalan
(berisi token & riwayat routing) — sudah di-gitignore agar aman saat repo publik.
