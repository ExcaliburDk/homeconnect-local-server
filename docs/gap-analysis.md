# Gap-analyse: `SukramJ/go-homeconnect2mqtt` til Siemens `EX877LYV1E/01` & `HB876GDS6S`

Denne analyse gennemgår `SukramJ/go-homeconnect2mqtt` (`v0.25.0`) op imod mål-enhederne og de to sekundære referenceprojekter (`hcpy2-0/hcpy` og `Asmir1975/homeconnect_direct`).

---

## 1. Arkitektur & styrker i `go-homeconnect2mqtt` (`v0.25.0`)

- **Transport & kryptering (`Dockerfile`, `docs/01-protocol.md`):**
  - Det officielle standalone-image (`ghcr.io/sukramj/go-homeconnect2mqtt:v0.25.0`) er bygget med `CGO_ENABLED=1 -tags tlspsk` mod OpenSSL (`libssl3`, `libcrypto3`). Det understøtter derfor **både** AES (`ws://<host>:80/homeconnect`) og TLS-PSK (`wss://<host>:443/homeconnect`) uden egen kompilering.
  - Kører som non-root (`uid 65532:65532`).
- **Konfiguration & secrets (`internal/config/`, `internal/profile/`):**
  - `config.yaml` og `devices.yaml` er adskilt, og enhver nøgle i `config.yaml` kan overskrives via miljøvariabler med præfikset `HC2M_` (`HC2M_MQTT_SERVER`, `HC2M_MQTT_LOGIN`, `HC2M_MQTT_PASSWORD`, osv.).
  - Hemmelige felter (`psk`, `psk64`, `iv`, `iv64`, `aesiv`, `deviceid`, `serialnumber`, `shipski`, `mac`) redigeres strukturelt væk i logs (`internal/profile/redact.go` og `internal/diag/env.go`).
- **MQTT-topics & HA Discovery (`docs/04-device-mapping.md`, `internal/hass/`):**
  - Bruger `mqtt-smarthome 2.0`-layout: `<MQTT_TOPIC>/connected` (`0`/`1`/`2`), `<MQTT_TOPIC>/status/<haId>/<Feature/Path>` med JSON `{"val", "ts", "lc"}`, og `<MQTT_TOPIC>/set/<haId>/<Feature/Path>`.
  - Publicerer ét samlet Home Assistant **device discovery-dokument** på `<HASS_BASE_TOPIC>/device/<slug>/config`, validerer det mod Home Assistants egne platform-regler (`go-ha-catalog` / `sanitizeForPlatform`) og rydder automatisk forældede per-entity discovery-topics og tombstones.
- **Robusthed (`docs/05-resilience.md`):**
  - Enhedsnedbrud/sleep isoleres pr. goroutine (FK-1), HMAC/AES-desync genstarter sessionen automatisk (FK-2), skrivevinduer med `541` retries op til 3×1 s (FK-5).
- **Udskiftelig `mapping.yaml`:**
  - `mapping.yaml` er **ikke** indlejret i binæren, men indlæses fra `--mapping` (`internal/mapping/catalog.go`). Vi kan derfor rette manglende entitets-mappings ved at montere en udvidet `config/mapping.yaml` — uden at skulle vedligeholde en lokal Go-fork eller custom `Dockerfile`.

---

## 2. Identificerede gaps og begrænsninger for mål-enhederne

| Område | Observation i `go-homeconnect2mqtt` v0.25.0 | Konsekvens for `HB876GDS6S` (ovn) & `EX877LYV1E/01` (kogeplade) | Afhjælpning i denne opsætning |
|---|---|---|---|
| **1. `HASS_DISCOVERY: curated` (default) + manglende ovn- & kogeplade-entries i upstream `mapping.yaml`** | `internal/hass/payload.go` (`primarySuffixes`) aktiverer kun generiske BSH-felter (`PowerState`, `OperationState`, `DoorState`, `RemainingProgramTime`, `ProgramProgress`, `ActiveProgram`, `SelectedProgram`, `RemoteControl*`, osv.). `mapping.yaml` mangler bl.a. **cavity-namespacede** ovn-features (`Cooking.Oven.Status.Cavity.001.*`, som ses på nyere Siemens-ovne som `HB774G1B1`), ovnlys-kontakter (`Cooking.Oven.Setting.OvenLightDuringOperation`, `Cooking.Oven.Setting.Light.Cavity.001.Power`, `Cooking.Oven.Setting.CavityIllumination`), stegetermometer (`CurrentMeatprobeTemperature`, `MeatprobePlugged`), samt kogepladens `CookingSensorLevel`. Desuden har `Cooking.Hob.Status.Zone.<n>.*` `enabled_by_default: false` i upstream `mapping.yaml`. | Med standard `curated`-indstillingen vil enten kogepladens zoner (`100`, `200`, `300`, `400`, `120`, `340`) blive **helt udeladt** i HA, eller ovnens temperatur/lys/stegetermometer mangle hvis firmwaren bruger `Cavity.001`-navne eller manglende flade entries. | Vi leverer en udvidet [`config/mapping.yaml`](../config/mapping.yaml) monteret via `--mapping /config/mapping.yaml`, som fremhæver alle relevante ovn- (både flade og `Cavity.001`) og kogepladezone-features i `curated` mode. |
| **2. `--mapping` erstatter hele upstream-kataloget** | `internal/mapping/catalog.go` (`mapping.Load`) læser kun én YAML-fil og merger ikke med `/app/mapping.yaml`. | En lille override-fil ville fjerne alle standard `BSH.Common.*`-mappings. | Vores [`config/mapping.yaml`](../config/mapping.yaml) tager fuldt udgangspunkt i upstream `mapping.yaml` og bygger ovenpå. |
| **3. Kogepladens syntetiske Start/Stop-knapper (`publishProgramControls`)** | `internal/hass/discovery.go` (`publishProgramControls`) tjekker kun om profilen har `KindActiveProgram` eller `KindSelectedProgram`, **ikke** om `access` er `readwrite` eller om `Type == Hob`. | I `homeconnect_direct`-fixturen `ex851lyv5e_hob.json` (samme iQ700 `LYV`-familie som `EX877LYV1E/01`) har `ActiveProgram` `access: "read"`. `go-homeconnect2mqtt` vil derfor stadig oprette `Start program`/`Stop program`-knapper i HA for kogepladen, selvom varmezoner ikke kan fjernstartes af sikkerhedshensyn. (Samme gælder hvis `PowerState` er `read`). | Dokumenteres eksplicit i [ha-discovery-and-mapping.md](ha-discovery-and-mapping.md). Knapperne deaktiveres/skjules i HA UI, og der antages **ingen** fjernstart på kogepladen. En Go-patch er ikke nødvendig for sikker drift, men kan evt. tilføjes senere hvis man ønsker helt at undertrykke knapperne. |
| **4. Ovnlys mappes som `switch`, ikke `light`** | `internal/hass/payload.go` (`classify`) understøtter kun `switch`, `select`, `sensor`, `binary_sensor`, `number` og `button` (ikke `light`). | Skrivbare boolske lysindstillinger (`OvenLightDuringOperation`, `Light.Cavity.001.Power`, `CavityIllumination`) bliver `switch`-entiteter i HA; `InteriorIlluminationActive` bliver `binary_sensor` (`device_class: light`). | Acceptabelt i daglig drift; i HA kan en `switch` evt. konverteres via HA's indbyggede *"Change device type of a switch"* helper til `light`. |
| **5. Dansk sprog (`LANGUAGE`)** | `internal/config/validate.go` tillader kun `"de"` og `"en"`. | Danske navne/enum-labels findes ikke i `internal/i18n/catalog_gen.go`. | Vi sætter `LANGUAGE: "en"` som standard. Ønskes danske entitetsnavne, kan `name:`-felterne i `config/mapping.yaml` oversættes frit (enum-værdier forbliver engelske). |
| **6. Ingen mDNS-resolver i Docker-imaget** | Upstream `Dockerfile` er Alpine uden Avahi/mDNS. | `.local`-værtsnavne (`<haId>.local`) fejler i `devices.yaml`. | `host:` skal være **statisk IP** (DHCP-reservation) eller internt DNS-navn. |
| **7. Atomisk programstart med options vs. 2-trins skrivning** | `internal/bridge/command.go` (`startSelectedProgram`) kalder `StartProgram(..., nil, ...)` uden options; options som `SetpointTemperature` eller `Duration` skrives særskilt via `/ro/values` (FK-5). | På nogle ovne afhænger tilgængeligheden/skrivbarheden af options (f.eks. temperatur) af, at et program først er valgt (`SelectedProgram`) eller aktivt (`ActiveProgram`). | Dokumenteres som driftsworkflow i HA (vælg program -> sæt evt. temp/tid -> tryk Start; brug evt. HA-script med kort pause/verify mellem trin). |
| **8. `DoorState` eksponeres som `enum` `sensor` (ikke `binary_sensor`)** | I `mapping.yaml` har `BSH.Common.Status.DoorState` `device_class: enum`, og Home Connect bruger ofte >2 værdier (`Open`, `Closed`, `Locked`). | HA modtager en `sensor` med tilstande som `Open`/`Closed`/`Locked` i stedet for en `binary_sensor`. | Gavnligt for en pyrolyseovn (`HB876GDS6S`), da `Locked` under pyrolyse bevares tydeligt. |

---

## 3. Behøver vi en lokal `Dockerfile` / patch?

**Konklusion: Nej, ikke i første omgang.**

- Alle kritiske behov (TLS-PSK + AES, non-root, log-redaction, ekstern MQTT-broker via `HC2M_*`, vedvarende diagreports via `HC2M_DATA_DIR`, samt udvidet ovn-/kogeplade-mapping via `--mapping /config/mapping.yaml`) løses rent via den officielle container `ghcr.io/sukramj/go-homeconnect2mqtt:v0.25.0` og `docker-compose.yml`.
- At undgå en custom Go-fork holder opgraderingsstien enkel og sikker. Hvis det ved fysisk test på `EX877LYV1E/01` eller `HB876GDS6S` skulle vise sig nødvendigt at patche selve protokol-laget (f.eks. atomisk start med options eller skjuling af syntetiske hob-knapper i koden), kan en `Dockerfile` nemt tilføjes oven på samme compose-struktur.
