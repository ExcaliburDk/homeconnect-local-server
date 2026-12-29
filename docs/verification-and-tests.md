# Verifikation, smoke-test & manuel hardware-tjekliste

## 1. Pre-flight check (før opstart)

1. **Valider Docker Compose-konfigurationen:**
   ```sh
   docker compose config
   ```
2. **Test kryptering og LAN-handshake mod begge enheder (`hc-util connection-test`):**
   > Enheden skal være tændt eller vågen på Wi-Fi (en helt slukket/sovende enhed kan nægte forbindelse).
   ```sh
   docker compose run --rm --entrypoint /app/hc-util homeconnect2mqtt connection-test /secrets/devices.yaml
   ```
   Forventet output:
   ```text
   ✓ siemens_oven_hb876gds6s: connected
   ✓ siemens_hob_ex877lyv1e: connected
   ```
   Fejler den med `no host` / timeout / `404`: kontrollér fast IP, subnet/VLAN og om apparatet er vågent. Fejler den med auth/crypto-fejl: kontrollér `connection_type`, `psk64` og `iv64`.

---

## 2. Smoke-test (MQTT topics, Discovery & logs)

Start containeren:
```sh
docker compose up -d
docker compose ps
```
Tjek at containerens healthcheck bliver `healthy` inden for ~30 sekunder.

### 2.1 Verificér MQTT-topics og payloads
Abonnér på alle bridge- og discovery-topics fra en klient med `mosquitto_sub`:

```sh
# 1. Bridge-status & enhedstelemetri
mosquitto_sub -h <BROKER_IP> -u <MQTT_USER> -P '<MQTT_PASS>' -t 'homeconnect/#' -v

# 2. Home Assistant Device Discovery-dokumenter
mosquitto_sub -h <BROKER_IP> -u <MQTT_USER> -P '<MQTT_PASS>' -t 'homeassistant/device/+/config' -v
```

**Forventede topics ved sund drift:**
- `homeconnect/connected` → `2` (betyder: forbundet til broker, mindst én enhed online; `1` = ingen enheder online; `0` = stoppet/LWT)
- `homeconnect/info` → JSON med `name: "go-homeconnect2mqtt"`, `version: "0.25.0"`, `appliances`, `language`
- `homeconnect/status/<OVN_HAID>/online` → `{"val":true,"ts":...,"lc":...}`
- `homeconnect/status/<OVN_HAID>/connection_state` → `{"val":"connected","ts":...,"lc":...}`
- `homeconnect/status/<OVN_HAID>/BSH/Common/Status/OperationState` → f.eks. `{"val":"Ready","ts":...,"lc":...}`
- `homeconnect/status/<KOGEPLADE_HAID>/online` → `{"val":true,"ts":...,"lc":...}`
- `homeassistant/device/siemens_oven_hb876gds6s/config` → retained JSON device document
- `homeassistant/device/siemens_hob_ex877lyv1e/config` → retained JSON device document

### 2.2 Verificér i Home Assistant
Gå til **Indstillinger → Enheder og tjenester → MQTT → Enheder**:
- Kontrollér at både `siemens_oven_hb876gds6s` og `siemens_hob_ex877lyv1e` optræder som enheder.
- Åbn ovnen (`HB876GDS6S`): tjek at `Operation state`, `Door`, `Current oven cavity temperature`, `Selected program`, `Active program`, `Remaining program time` og `Remote start` findes (og at antallet ikke drukner i disabled/ukendte entiteter).
- Åbn kogepladen (`EX877LYV1E/01`): tjek at zonestatus (`Zone 100`/`200`/`300`/`400`, evt. `120`/`340`) opdateres når du tænder en gryde på pladen.

---

## 3. Reconnect-test (strømafbrydelse / Wi-Fi-drop)

1. **Test 1 — Enhed slukkes / mister Wi-Fi (simuleret strømafbrydelse eller router-blokering):**
   - Afbryd Wi-Fi eller strømmen for den ene enhed (f.eks. `EX877LYV1E/01`), mens den anden (`HB876GDS6S`) forbliver online.
   - **Forventet resultat:**
     - `homeconnect/status/<KOGEPLADE_HAID>/connection_state` skifter til `reconnecting` / `offline`, og `…/online` skifter til `{"val":false,...}`.
     - Entiteterne for kogepladen bliver `Unavailable` i Home Assistant.
     - **Ovnen forbliver `online`** og upåvirket (per-device isolation, FK-1).
     - Containeren genstarter **ikke** (`docker compose ps` viser stadig samme uptime og `healthy`).
   - Tænd/genopret Wi-Fi til enheden.
   - **Forventet resultat:** Inden for `RECONNECT_MAX` (30 s + jitter) genoprettes WebSocket-forbindelsen automatisk, `…/online` bliver `true`, og alle aktuelle værdier gensynkroniseres.

2. **Test 2 — Broker-genstart / netværksdrop til MQTT:**
   - Genstart din MQTT-broker kortvarigt.
   - **Forventet resultat:** Bridgen genforbinder automatisk til brokeren, nulstiller sin circuit breaker, og genpublicerer `homeconnect/connected = 2`, discovery-dokumenter og retained status-værdier.

---

## 4. Log-niveau & audit for ingen lækage af nøgler

1. **Midlertidig debug-logning via MQTT (uden container-genstart):**
   ```sh
   mosquitto_pub -h <BROKER_IP> -u <MQTT_USER> -P '<MQTT_PASS>' \
     -t 'homeconnect/maintenance/set/loglevel' -m 'debug'
   ```
   *(Husk at sætte den tilbage til `info` bagefter, eller genstart containeren).*
   ```sh
   mosquitto_pub -h <BROKER_IP> -u <MQTT_USER> -P '<MQTT_PASS>' \
     -t 'homeconnect/maintenance/set/loglevel' -m 'info'
   ```
2. **Audit af logs og `./logs/diagreports/` for hemmelige nøgler:**
   Kør følgende tjek på værten (udskift de første 6–8 tegn af din faktiske `psk64` og `iv64` fra `secrets/devices.yaml`):
   ```sh
   # Tjek container-logs for u-redigerede nøgler eller passwords:
   docker compose logs --no-color | grep -E '<DE_FOERSTE_8_TEGN_AF_PSK64>|<DE_FOERSTE_8_TEGN_AF_IV64>|<DIN_MQTT_ADGANGSKODE>'
   
   # Tjek vedvarende diagreports i ./logs/diagreports/:
   grep -rnE '<DE_FOERSTE_8_TEGN_AF_PSK64>|<DE_FOERSTE_8_TEGN_AF_IV64>|<DIN_MQTT_ADGANGSKODE>' ./logs/
   ```
   **Krav:** Begge kommandoer skal returnere **tomt output** (exit code 1 i grep = ingen matches). I logs skal du højst se `[REDACTED]` ved nøglefelter.

---

## 5. Hvad kræver manuel verifikation på fysisk hardware?

Da vi ikke har adgang til dine fysiske apparaters profiler eller LAN herfra, skal følgende punkter verificeres direkte på din hardware:

1. **Transportprotokol (`AES` vs. `TLS`) pr. enhed:**
   - Hverken `EX877LYV1E/01` eller `HB876GDS6S` kan med 100 % sikkerhed afgøres uden profil-ZIP'en (`<haId>.json` -> `connectionType`, `psk64`, `iv64`). Nyere Bosch/Siemens bruger typisk `AES` (port 80), mens ældre firmware bruger `TLS` (TLS-PSK på port 443). Begge virker i container-imaget, men `secrets/devices.yaml` skal matche `<haId>.json`.
2. **Præcist feature-namespace på `HB876GDS6S`:**
   - Verificér via `hc-util dump /config/profiles/<OVN_HAID>.json`, om din ovns firmware bruger flade navne (`Cooking.Oven.Status.CurrentCavityTemperature`, `Cooking.Oven.Setting.OvenLightDuringOperation`) eller `Cavity.001`-navne (`Cooking.Oven.Status.Cavity.001.CurrentTemperature`, `Cooking.Oven.Setting.Light.Cavity.001.Power`) — og hvilke lys-/stegetermometer-features modellen eksponerer. Tilpas evt. `enabled_by_default` i `config/mapping.yaml` efter `hc-util dump`-outputtet.
3. **Permanent fjernstart vs. engangs-aktivering på `HB876GDS6S`:**
   - Test fysisk på ovnen, hvornår `RemoteControlStartAllowed` skifter til `true`/`false` (f.eks. efter døråbning), og om `BSH.Common.Setting.RemoteControlLevel` kan sættes til permanent fjernstart på netop din firmware.
4. **Skrivbarhed af `PowerState`, `ChildLock` og zonenavne på `EX877LYV1E/01`:**
   - Kør `hc-util dump /config/profiles/<KOGEPLADE_HAID>.json` og tjek hvilke zone-numre (`100`, `120`, `200`, `300`, `340`, `400`) og flex-kombinationszoner der faktisk findes og opdateres på din `EX877LYV1E/01`, samt at `PowerState`/`ActiveProgram` opfører sig read-only som forventet.
5. **Dvaletilstand / Wi-Fi-adfærd når apparaterne er slukket:**
   - Observer i `logs`/MQTT over 24 timer, om kogepladen eller ovnen lukker WebSocket-serveren helt når den er slukket på hovedafbryderen/standby, og bekræft at `online` skifter pænt mellem `true` og `false` uden fejl-spam eller HMAC-lækage.
