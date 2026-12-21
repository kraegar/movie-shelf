# Movie Shelf

Local-admin-to-static-site web application for cataloging physical movies (`DVD`, `Blu-ray`, `4K`), tracking Plex availability from a local NAS, and publishing a sanitized static bundle to Google Cloud Storage (`https://example.com/movies`).

## Quick Start

1. Copy `config.example.json` to `config.json` and fill in:
   - `tmdb_api_key` (TMDB v3 API key or v4 Read Access Token)
   - `plex_url` (e.g. `http://192.168.1.100:32400`) and `plex_token` (`X-Plex-Token`)
   - `gcs_bucket` (`gs://your-bucket-name`) and `gcs_prefix` (`movies/`)
2. Launch the local admin server:
   - **Windows:** Double-click **`run_admin.bat`** or run **`.\run_admin.ps1`** in PowerShell.
   - **Linux / macOS:** Run **`./run_admin.sh`** (`chmod +x run_admin.sh` if needed).

The launcher creates `.venv/`, installs `requirements.txt`, builds an initial `site/movies.json`, starts Uvicorn on `127.0.0.1:8001` (or `admin_host`/`admin_port`), and opens the admin UI.

## Project Structure

- `app.py` — Local FastAPI admin & scanner server (`/`, `/scan`, `/api/*`, `/images/`, `/preview/`).
- `storage.py` — Shared paths, atomic JSON helpers, WebP poster resizer, and strict public allowlist serializer.
- `tmdb_upc.py` — Configurable UPC lookup client, disc-edition noise stripper, TMDB search/details, queue processor, and WebP poster cacher.
- `plex_sync.py` — Local Plex Media Server sync (`X-Plex-Token`) matching by TMDB/IMDb GUID with `(normalized_title, year)` fallback.
- `publish.py` — Generates stripped `site/movies.json` and runs `gcloud storage rsync` to GCS.
- `templates/scan.html` — Mobile-friendly barcode scanner (`/scan`) using `html5-qrcode`.
- `templates/admin.html` — Local admin UI (Movies, Queue & Needs Review, Plex Sync, TMDB search/rematch, Preview, Publish).
- `site/` — Static public site (`index.html`, `styles.css`, `app.js`, generated `movies.json`).
- `data/` & `images/` — Local master DB (`movies.json`, `scan_queue.json`) and cached WebP posters (`{id}.webp`). Never published directly.

## Configuration Keys & Environment Variables

`config.json` (gitignored) supports:

| Key | Env Override | Purpose |
| --- | --- | --- |
| `tmdb_api_key` | `TMDB_API_KEY` | TMDB v3 API key or v4 Bearer token |
| `upc_api_provider` | — | `"upcitemdb"` (default) or `"custom"` |
| `upc_api_url` | — | UPC lookup endpoint (`https://api.upcitemdb.com/prod/trial/lookup` or custom URL with optional `{upc}`) |
| `upc_api_key` | `UPC_API_KEY` | Optional UPC API key / Bearer token |
| `plex_url` | `PLEX_URL` | Local NAS Plex URL, e.g. `http://192.168.1.100:32400` |
| `plex_token` | `PLEX_TOKEN` | Plex `X-Plex-Token` (never shipped to GCS) |
| `plex_verify_ssl` | — | Set `false` if using `https://<nas-ip>:32400` with a self-signed cert |
| `plex_movie_libraries` | — | Optional list of Plex library names to scan (empty = all movie libraries) |
| `gcs_bucket` | — | Target GCS bucket (`gs://your-bucket-name`) |
| `gcs_prefix` | — | Target prefix (`movies/`) |
| `site_url` / `home_url` / `site_title` | — | Public site metadata |
| `admin_host` / `admin_port` | `ADMIN_HOST` / `ADMIN_PORT` | Server bind address (defaults to `127.0.0.1:8001`) |

## Mobile `/scan` & Automatic HTTPS Camera Access

Mobile browsers (Android Chrome / iOS Safari) require **HTTPS** to access the camera via `getUserMedia`.

`run_admin.bat` / `run_admin.ps1` / `run_admin.sh` automatically enable HTTPS on startup:
- **If Tailscale is installed and online**: binds locally and runs `tailscale serve --bg https / http://127.0.0.1:8001` for a trusted `https://<machine>.ts.net/scan` URL.
- **Otherwise (default on LAN)**: runs `ensure_ssl_cert.py` to generate a self-signed TLS certificate (valid 825 days, including `127.0.0.1` and your current LAN IP) in `data/certs/`, binds Uvicorn to `0.0.0.0:8001` over HTTPS, and prints the phone URL.

Click **📱 Phone Scan** in the admin toolbar to view the scannable QR code and exact phone URL.
- **First visit on your phone (self-signed LAN cert)**: tap **Advanced → Proceed** once in Chrome/Safari to trust the local cert and unlock camera scanning.
- **Windows Firewall**: on first launch in LAN mode, `run_admin.ps1` / `run_admin.bat` checks for an inbound Private-network rule (`Movie Shelf Admin (TCP 8001)`) and prompts once (UAC) to add it so your phone on Wi-Fi can reach `/scan`.

## Availability States & Plex Matching Rules

Every movie has one of three availability states:
- **`both`** — Owned on physical disc (`DVD`, `Blu-ray`, `4K`) **and** matched on Plex.
- **`plex_only`** — On Plex without a scanned/added physical disc.
- **`disc_only`** — Owned on physical disc, not currently on Plex.

When you click **Sync Plex** (or run `plex_sync.py`), the local server queries your NAS Plex movie libraries with `includeGuids=1`:
1. Matches existing disc movies in order: **TMDB GUID** (`tmdb://<id>`), **IMDb GUID** (`imdb://tt...`), and **`(normalized_title, year)`** fallback (±1 year tolerance).
2. Imports any unmatched Plex movies as **`plex_only`** and caches their posters locally from Plex as WebP.
3. Removes stale auto-imported `plex_only` records if they were deleted from Plex.

Manual `plex_match_mode` values:
- `auto` — Follows Plex sync (`yes` if matched, `no` otherwise)
- `yes` / `no` / `partial` — Manual override (e.g. multi-movie box sets or alternate cuts)

## CLI & Dry-Run Publish Commands

```powershell
# Sync Plex availability from local NAS
.\.venv\Scripts\python.exe plex_sync.py

# Build sanitized site/movies.json only (strips tokens, UPCs, private notes, hidden items)
.\.venv\Scripts\python.exe publish.py --build-only

# Dry-run GCS rsync
.\.venv\Scripts\python.exe publish.py --dry-run

# Publish live to GCS
.\.venv\Scripts\python.exe publish.py
```
