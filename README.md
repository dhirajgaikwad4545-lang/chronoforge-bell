# ChronoForge — Smart Institutional Bell System (ESP8266 Dual-Mode)

ChronoForge turns a weekly college/school timetable PDF into an automated bell schedule that runs on an **ESP8266 NodeMCU** (41 weekly bell rows: Mon–Fri 7 periods, Sat 6 periods, Sun off, lunch 12:00–13:00 excluded, `END_TIME_ONLY` trigger, 10-second active-LOW relay ring on `D1`).

This clean deployable edition supports **both connection modes** (switchable in **Settings**):

1. **Cloud Polling Mode (Recommended for Render / Public HTTPS)**
   - The website runs on **Render** over HTTPS.
   - The **ESP8266 polls outbound** every 10 seconds to `/api/device/sync` and sends heartbeats every 30 seconds to `/api/device/heartbeat` using the `X-Device-Key` header.
   - Works behind NAT, college routers, mobile hotspots — **no static IP or port forwarding required**.
2. **Direct LAN Mode (Same Wi-Fi)**
   - Flask runs locally on a PC/Raspberry Pi on the same network as the ESP8266 and calls `http://<ESP_IP>:80/...` directly.

---

## Project Structure

```
ChronoForge/
├── backend/
│   ├── app.py              # Flask backend + dual-mode ESP8266 API
│   ├── requirements.txt    # Flask, pypdf, requests, gunicorn
│   └── uploads/.gitkeep
├── frontend/
│   ├── index.html
│   ├── login.html          # Dedicated Login & First-Time Manager Setup page
│   ├── script.js
│   └── style.css
├── esp8266/
│   └── chronoforge_esp8266/
│       └── chronoforge_esp8266.ino   # Fixed JSON parser + Cloud Polling + LAN server
├── data/                   # SQLite DB (created automatically)
├── Procfile                # Render/Gunicorn start command
├── render.yaml             # Render Blueprint config
├── .gitignore
└── README.md
```

---

## 1. Publish the Website to Render

1. Push this `ChronoForge/` folder to a **new GitHub repository** (keep it clean — secrets are excluded by `.gitignore`).
2. Sign in to [Render](https://render.com) → **New +** → **Blueprint** (select your repo).
   - Render reads `render.yaml` automatically and creates the `chronoforge-bell` web service with:
     - Build: `pip install -r backend/requirements.txt`
     - Start: `gunicorn --chdir backend app:app --bind 0.0.0.0:$PORT --workers 1 --threads 4 --timeout 120`
     - Health check: `/api/health`
     - Auto-generated `DEVICE_API_KEY`
     - `DEFAULT_CONNECTION_MODE=cloud`
3. Wait for the deploy to finish and copy your public URL (e.g. `https://chronoforge-bell.onrender.com`).
4. Open your Render URL — you'll be taken to `/login`:
   - On first launch (if `MANAGER_USERNAME` / `MANAGER_PASSWORD` env vars aren't set), complete the **First-Time Manager Setup** form to create the single **Manager** account. Once created, setup permanently locks itself.
   - Sign in as Manager, then open the **Users** tab to add, enable/disable, reset passwords for, or delete regular **User** accounts.
   - **Permissions:** Only the **Manager** can manage users, edit **Settings / Device API Key**, or **Clear ESP8266 Schedule**. Both Manager and Users can upload, edit, validate, dispatch schedules, view logs, and trigger the 10s bell test.
5. Open **Settings** → copy the **Device API Key**.

> **Note on Render Free Tier:** Free instances spin down when idle and use an ephemeral filesystem (so SQLite data resets on restart/redeploy). The **ESP8266 keeps its schedule in EEPROM**, so bells continue ringing even if Render sleeps! For persistent web history across redeploys, upgrade to a Starter plan and attach a Persistent Disk mounted at `/var/data` with `DATA_DIR=/var/data`.

---

## 2. Flash the ESP8266 NodeMCU Firmware

1. Open `esp8266/chronoforge_esp8266/chronoforge_esp8266.ino` in **Arduino IDE**.
2. Select Board: **NodeMCU 1.0 (ESP-12E Module)**.
3. Edit the top config block locally (do NOT commit real passwords to GitHub):
   ```cpp
   const char* WIFI_SSID       = "YOUR_WIFI_SSID";
   const char* WIFI_PASSWORD   = "YOUR_WIFI_PASSWORD";

   const bool ENABLE_CLOUD_SYNC = true;
   const char* SERVER_BASE_URL  = "https://chronoforge-bell.onrender.com";
   const char* DEVICE_API_KEY   = "PASTE_DEVICE_API_KEY_FROM_RENDER";
   ```
4. Upload to the NodeMCU and open **Serial Monitor** at `115200` baud.
5. Confirm:
   - Wi-Fi connects and prints its IP address.
   - Within ~10–30 seconds, the Render dashboard shows **ESP8266 Connected** with Mode `Cloud Polling (HTTPS)`.

### Using Direct LAN Mode Instead

1. Run the backend locally:
   ```bash
   cd backend
   pip install -r requirements.txt
   python app.py
   ```
2. Open `http://127.0.0.1:5000` → **Settings** → switch **Connection Mode** to **Direct LAN**.
3. Enter the ESP8266's IP address (from Serial Monitor), port `80`, save settings.

---

## 3. API Reference

### Auth & User Management APIs
| Method | Path | Access | Description |
|--------|------|--------|-------------|
| GET | `/login` | Public | Login & first-time Manager setup page |
| GET | `/api/auth/status` | Public | Auth state, `setup_required`, current user |
| POST | `/api/auth/setup` | Public (1st run only) | Create the single Manager account |
| POST | `/api/auth/login` | Public | Sign in (Manager or User) |
| POST | `/api/auth/logout` | Any | Sign out |
| POST | `/api/auth/change-password` | Logged-in | Change own password |
| GET/POST | `/api/users` | Manager only | List or add `user` accounts |
| PATCH/DELETE | `/api/users/<id>` | Manager only | Enable/disable, reset password, or delete user |

### Dashboard APIs
| Method | Path | Access | Description |
|--------|------|--------|-------------|
| GET | `/api/health` | Public | Liveness check |
| GET | `/api/status` | Logged-in | Device status, connection mode, active schedule |
| POST | `/api/upload` | Logged-in | Extract 41-row weekly schedule from PDF |
| GET/POST | `/api/schedule` | Logged-in | Read or save schedule version |
| POST | `/api/schedule/validate` | Logged-in | Validate schedule rows |
| POST | `/api/send-to-esp32` | Logged-in | Dispatch (LAN) or queue (Cloud) schedule |
| POST | `/api/schedule/clear` | Manager only | Clear schedule on ESP8266 |
| POST | `/api/bell/test` | Logged-in | Trigger 10-second manual bell test |
| GET | `/api/esp32/time` | Logged-in | Read ESP8266 synced IST time |
| GET/POST | `/api/settings` | Manager only | Connection mode, Device API key, LAN host/port |
| GET | `/api/logs` | Logged-in | Activity log |

### ESP8266 Cloud Polling APIs (`X-Device-Key` required)
| Method | Path | Description |
|--------|------|-------------|
| POST | `/api/device/heartbeat` | Report Wi-Fi, IP, RSSI, time, schedule count/version |
| GET | `/api/device/sync?version=N` | Pull new schedule & pending commands |
| POST | `/api/device/ack` | Acknowledge synced schedule or executed command |

### ESP8266 Local HTTP Endpoints (port 80)
`GET /`, `GET /status`, `GET /time`, `GET /schedule`, `POST /schedule` (fixed!), `GET/POST /bell/test`, `GET/POST /schedule/clear`

---

## 4. Security Notes

- **Important:** Do **not** upload `backend/.env` or `esp32/finalesp8266.txt` from the original `Downloads/ChronoForge (2)` folder to GitHub — they contain real credentials. Consider rotating any API keys or passwords that were stored in those files.
- **Electrical Safety:** The relay switches **220V AC mains**. All mains wiring must be performed by a qualified electrician inside an insulated enclosure.
