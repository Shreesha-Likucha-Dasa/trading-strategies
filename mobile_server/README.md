# Mobile Server — Run `app_v3_1` & `signal_app` on a Spare Android Phone

Lightweight on-demand launcher, authenticated reverse proxy, mobile portrait CSS overrides, and Cloudflare HTTPS tunnel for running **Straddle V3.1 Strategy Lab** (`app_v3_1.py`) and **Flagship Signal Engine** (`signal_app.py`) on a spare ARM64 Android phone over ADB — with **zero modifications** to any existing project or desktop UI files.

---

## Architecture

- **Always-on lightweight standby (~90 MB RAM total)**:
  - `mobile_server/launcher.py` (port `8780`) serves the login page (`/login`), the two-app front page (`/`), and proxies `/v3_1/` and `/signal/`.
  - `mobile_server/tunnel_supervisor.py` keeps `cloudflared` running and writes the live HTTPS URL to `mobile_server/tunnel_url.txt`.
  - Neither `app_v3_1.py` (`8769`) nor `signal_app.py` (`8770`) runs until you click **Start & Open** from the front page.
- **Single-App Mode (on by default)**: Starting one app automatically stops the other so heavy backtesting does not exhaust phone RAM (you can uncheck it on the front page to run both).
- **Safe Internet Exposure**:
  - HTTPS end-to-end via `cloudflared` outbound tunnel (no router port forwarding required).
  - Access password hashed with PBKDF2-SHA256 (`120,000` iterations) in `.auth_config.json` on the phone.
  - HMAC-SHA256 signed `HttpOnly; SameSite=Lax` session cookie (`Secure` behind HTTPS), `X-Frame-Options: SAMEORIGIN`, `X-Content-Type-Options: nosniff`, and per-IP login rate limiting (`10` failed attempts per `5` minutes).
- **Mobile Portrait Adaptation (Zero Desktop Regression)**:
  - `mobile_server/static/mobile_overrides.css` is injected in-memory only for `/v3_1/` and `/signal/` and strictly scoped inside `@media (max-width: 768px)`, leaving desktop layouts and original static files untouched.

---

## Files in `mobile_server/`

| File | Purpose |
| :--- | :--- |
| `launcher.py` | Lightweight HTTP server, auth/session handler, on-demand process manager, and reverse proxy |
| `static/login.html` | Password unlock page |
| `static/index.html` | Front page listing `app_v3_1` and `signal_app` with live RAM/uptime/status and Start/Stop controls |
| `static/mobile_overrides.css` | Portrait-screen responsive overrides (`<= 768px`) injected by the proxy |
| `tunnel_supervisor.py` | Supervises `cloudflared` (`--protocol http2 --edge-ip-version 4`) and records `tunnel_url.txt` |
| `phone_start.sh` / `phone_stop.sh` | Starts/stops `launcher.py`, `tunnel_supervisor.py`, `cloudflared`, and child apps on the phone |
| `remap_phone_cache.py` | Remaps SQLite paths and `mtime_ns`/directory signatures on the phone copy of `straddle_cache.sqlite` |
| `setup_phone.py` | End-to-end ADB deployment script (provisions runtime, code, Bhavcopy data, cache, and starts services) |
| `adb_manage.py` | Laptop CLI to inspect status/URL/password, view logs, or start/stop/restart the phone server |

---

## Prerequisites

1. **Spare Android Phone**: `arm64-v8a` (e.g., Android 11–14) with **Developer Options -> USB debugging** enabled and connected to Wi-Fi/internet.
2. **Laptop**:
   - `adb` (`~/Android/Sdk/platform-tools/adb` or `adb` on `PATH`)
   - `dpkg-deb`, `tar`, Python `3.10+`
   - Local `nse_fo_bhavcopy/` and (optionally) `.cache/straddle_cache.sqlite` populated.

*(Note: Everything runs natively inside `/data/local/tmp/` under `uid=2000 shell`, so no APK installation or root access is needed.)*

---

## First-Time Setup on a Spare Phone

1. Connect the phone over USB and verify ADB sees it:
   ```bash
   adb devices -l
   ```
2. Run the automated setup script from the repository root:
   ```bash
   python3 mobile_server/setup_phone.py
   ```
   This will:
   - Download Termux's native ARM64 Bionic packages (`python` 3.14, `python-numpy`, `python-pandas`, `cloudflared`, `ca-certificates`, `openssl`, `libsqlite`, etc.) and pure-Python wheels (`requests`, `python-dateutil`, `pytz`, `tzdata`, etc.) and install them into `/data/local/tmp/runtime` on the phone.
   - Push the project code, `nse_fo_bhavcopy/`, and a clean SQLite backup of `.cache/straddle_cache.sqlite` into `/data/local/tmp/trading-strategies`.
   - Run `remap_phone_cache.py` on the phone so all cached days and monthly slices match phone paths and timestamps immediately.
   - Disable Android Doze idle (`dumpsys deviceidle disable`), keep USB awake (`svc power stayon usb`), and launch `phone_start.sh`.

3. Wait ~15–30 seconds for Cloudflare DNS propagation, then check the live URL and initial generated password:
   ```bash
   python3 mobile_server/adb_manage.py status
   ```
   The initial random password is displayed only while it is still stored in plaintext for first-use recovery. A password set with `LAUNCHER_PASSWORD` is stored as a hash and cannot be displayed later.

4. *(Recommended for Flagship Signal Engine)* Pre-warm `.cache/signal_cache.sqlite` once if you want Signal Engine backtests/scans to be instant on first click rather than indexing all `1,344` Bhavcopy days during the first browser request:
   - You can start Signal once and let its background prewarm finish, or prewarm `SignalDataStore(...).get_panel()` directly on the phone via ADB before opening the UI.

---

## Daily Usage & Management

From your laptop (with ADB connected):

```bash
# Show live HTTPS URL, access password, phone Wi-Fi IP, and running processes
python3 mobile_server/adb_manage.py status

# Start / Stop / Restart launcher + tunnel on the phone
python3 mobile_server/adb_manage.py start
python3 mobile_server/adb_manage.py stop
python3 mobile_server/adb_manage.py restart

# Tail launcher.log and cloudflared.log on the phone
python3 mobile_server/adb_manage.py logs
```

If you have multiple ADB devices connected, pass `-s <DEVICE_SERIAL>`:
```bash
python3 mobile_server/adb_manage.py status -s 5X5DYPWSAMHQ4XKZ
```

### Pushing Code Updates to the Phone
After pulling or editing code on your laptop, push code-only updates (without re-uploading the runtime or 3.7 GB of Bhavcopy/cache) and restart:
```bash
python3 mobile_server/setup_phone.py --code-only
```

---

## Changing or Resetting the Access Password

On first startup, `launcher.py` generates a random password and stores its PBKDF2-SHA256 hash in `/data/local/tmp/trading-strategies/mobile_server/.auth_config.json` on the phone. The file is excluded from Git. `adb_manage.py status` can show the initial generated password, but it cannot reveal a custom password because only its hash is saved.

To set or reset a password (and invalidate existing login sessions), remove the phone's auth file and start the launcher once with `LAUNCHER_PASSWORD` set:

```bash
adb shell rm -f /data/local/tmp/trading-strategies/mobile_server/.auth_config.json
adb shell "LAUNCHER_PASSWORD='REPLACE_WITH_A_STRONG_PASSWORD' sh /data/local/tmp/trading-strategies/mobile_server/phone_start.sh"
```

Replace the placeholder with your own strong password. Avoid leading/trailing spaces (the launcher trims them) and avoid leaving the real value in shell history. The launcher saves the password hash and a new session-signing key; later starts do not need `LAUNCHER_PASSWORD`, and existing login cookies stop working. The custom password cannot be recovered from `adb_manage.py status`; if forgotten, repeat the reset steps. Restarting a Quick Tunnel also rotates its `*.trycloudflare.com` URL unless you configure a named tunnel below.

---

## Optional: Fixed Custom URL (Named Cloudflare Tunnel)

Quick Tunnels (`*.trycloudflare.com`) require zero Cloudflare account setup, but generate a new random URL whenever `cloudflared` restarts. To keep a permanent custom domain:

1. Create a Tunnel in the Cloudflare Zero Trust dashboard pointing to `http://127.0.0.1:8780` and copy its tunnel token.
2. Start the server on the phone with `CLOUDFLARE_TUNNEL_TOKEN` exported (e.g., via `adb shell "CLOUDFLARE_TUNNEL_TOKEN='...' sh /data/local/tmp/trading-strategies/mobile_server/phone_start.sh"`). `tunnel_supervisor.py` automatically detects `CLOUDFLARE_TUNNEL_TOKEN` and runs `cloudflared tunnel run --token ...`.

---

## Important Notes & Troubleshooting

- **USB cable can be unplugged**: `phone_start.sh` detaches the processes with `nohup` (adopted by `init`), so the server stays online over Wi-Fi even after unplugging USB. Keep the phone plugged into a charger for 24/7 operation.
- **Phone Reboots**: Because the server runs in `/data/local/tmp/` rather than an installed Android `BOOT_COMPLETED` app, it will **not** auto-start after a phone reboot. After a reboot, reconnect ADB and run:
  ```bash
  python3 mobile_server/adb_manage.py start
  ```
- **Tunnel URL takes ~15–40s to resolve**: Newly created `*.trycloudflare.com` subdomains can take up to ~40 seconds for public DNS propagation before opening in a browser.
- **ADB shows `offline`**: Unlock the phone screen and replug the USB cable, or run `adb reconnect offline`.
- **Wi-Fi disconnects on sleep / weak AP**: Check `python3 mobile_server/adb_manage.py status` to verify the phone has an active `wlan0` IPv4 address.
