# Home Connect Local Server

Local-first, cloud-free LAN bridge, Material 3 Web UI, built-in Profile Downloader, and Home Assistant MQTT Auto-Discovery server for **Home Connect** appliances (tested with **Siemens iQ700 `EX877LYV1E/01` induction hob** and **`HB876GDS6S` built-in oven**), sharing the same architecture and Material 3 design system as [`miele-local-server`](https://github.com/ExcaliburDk/miele-local-server) and [`tado-local-server`](https://github.com/ExcaliburDk/tado-local-server).

Companion Home Assistant integration: [`homeconnect-local-homeassistant`](https://github.com/ExcaliburDk/homeconnect-local-homeassistant).

---

## Features

- **100% Local Encrypted LAN Control (`crypto.py`, `device.py`):**
  - Supports **AES-256-CBC/HMAC** (`ws://<IP>:80/homeconnect`) and **TLS 1.2 PSK** (`wss://<IP>:443/homeconnect` via `ssl.HAS_PSK`).
  - Automatic reconnect with exponential backoff/jitter and encryption resync.
- **Built-in Home Connect Profile Downloader & Embedded Browser (`cloud.py`, `browser_login.py`):**
  - Integrated EU / NA / CN OAuth PKCE flow with an embedded server-side Chromium CDP stream (`Page.startScreencast` + pointer/keyboard/CAPTCHA drag-and-drop over WebSocket) — captures `hcauth://auth/prod` automatically with zero DevTools/F12 required.
  - Saves reusable backup ZIPs / `hcpy` JSON files in `/data/profiles/`, matches LAN IPs automatically via mDNS, and connects appliances immediately.
- **Material 3 Web UI on port `5002` (`http://<HOST>:5002/`):**
  - **Oven (`HB876GDS6S`):** Current/target/meat-probe temperature, 165 English-translated & grouped oven programs (`Heating Modes` first), Power (`On`/`Standby`), Fast Pre-Heat, Delayed Start, Kitchen Timer, Light control, Start/Pause/Stop, active event acknowledgment, Cycle History & Statistics.
  - **Induction Hob (`EX877LYV1E/01`):** Live cooking zone matrix (`Zones 100 / 200 / 300 / 400` + flex zones), Child Lock, Bridge Zones (`SplitMode`/`JoinMode`), Kitchen Timer, and strict safety locks blocking remote heating-zone start across UI, REST API, and MQTT.
  - **Clean 4-Section Setup Modal:** `Browser Login`, `ZIP & Backups`, `LAN & Manual` (`mDNS + /homeconnect probe`), and `Login URL`.
  - **Sanitized Diagnostics Export (`GET /devices/{id}/diagnostics`):** One-click export with keys and host IP redacted.
- **Home Assistant Integration Options:**
  - Built-in **MQTT Auto-Discovery** (`homeassistant/device/<slug>/config`, 67 entities for EX877LYV1E / 33 entities for HB876GDS6S).
  - Native **REST + SSE** custom integration: [`homeconnect-local-homeassistant`](https://github.com/ExcaliburDk/homeconnect-local-homeassistant).

---

## Quick Start (Docker / QNAP)

```sh
docker compose up -d
# Or on QNAP:
./qnap-update.sh
```

Then open **`http://<HOST-IP>:5002/`** (and Swagger API docs at `/docs`).

See also:
- [docs/gap-analysis.md](docs/gap-analysis.md)
- [docs/onboarding-and-network.md](docs/onboarding-and-network.md)
- [docs/ha-discovery-and-mapping.md](docs/ha-discovery-and-mapping.md)
- [docs/verification-and-tests.md](docs/verification-and-tests.md)
