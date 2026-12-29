# Home Assistant MQTT Discovery & Entitetsmapping

## 1. Sådan virker Auto-Discovery i `go-homeconnect2mqtt`

Bridgen opretter ikke én config pr. entitet, men ét samlet **Home Assistant Device Discovery-dokument** pr. enhed på:

```text
<HASS_BASE_TOPIC>/device/<node_id>/config
```

- For vores opsætning i `secrets/devices.yaml.example`:
  - `homeassistant/device/siemens_oven_hb876gds6s/config`
  - `homeassistant/device/siemens_hob_ex877lyv1e/config`
- Alle state-topics bruger enhedens hardware-ID (`<haId>`) under `<MQTT_TOPIC>/status/<haId>/<Feature/Path>` med JSON-payload:
  ```json
  {"val": "Run", "ts": 1735456200000, "lc": 1735456100000}
  ```
- **Tilgængelighed (`availability_mode: all`):** Hver entitet er kun `online` i Home Assistant, når **både** `<MQTT_TOPIC>/connected` er `online` (dvs. `1` eller `2` — bemærk: broker LWT skriver `offline` hvis containeren dør) **og** `<MQTT_TOPIC>/status/<haId>/online` er `online`. Hvis enheden slukkes helt på kontakten eller går i dyb dvale, markeres den som `unavailable` i HA uden at hele bridgen fejler.
- **Discovery-scope (`HASS_DISCOVERY: curated`):** Med vores tilpassede [`config/mapping.yaml`](../config/mapping.yaml) eksponeres et rent, udvalgt sæt af entiteter som aktive i HA. Ønsker du at inspicere *alle* rå features fra enheden, kan du midlertidigt sætte `HC2M_HASS_DISCOVERY=full` i `.env` (long-tail entiteter oprettes som *disabled-by-default* i HA).

---

## 2. Ovn — Siemens iQ700 `HB876GDS6S`

Afhængigt af firmware-generation kan `HB876GDS6S` eksponere enten flade `Cooking.Oven.*`-features (som f.eks. `HSG636XS6`) eller cavity-namespacede `Cooking.Oven.*.Cavity.001.*`-features (som f.eks. `HB774G1B1`). Vores [`config/mapping.yaml`](../config/mapping.yaml) dækker **begge varianter**; HA modtager kun de features, som din faktiske profil indeholder.

| Kategori | Home Connect Feature (flad / `Cavity.001`) | HA Platform | Enhed / Værdier | Noter |
|---|---|---|---|---|
| **Strøm** | `BSH.Common.Setting.PowerState` | `select` | `On`, `Standby` (evt. `MainsOff`) | Skrivbar hvis profilens `access` er `readwrite`. |
| **Driftstatus** | `BSH.Common.Status.OperationState` *(el. `Cavity.001.OperationState`)* | `sensor` (`enum`) | `Inactive`, `Ready`, `DelayedStart`, `Run`, `Pause`, `Finished`, `Error`, … | Primær driftstatus. |
| **Aktuel temperatur** | `Cooking.Oven.Status.CurrentCavityTemperature` / `Cooking.Oven.Status.Cavity.001.CurrentTemperature` | `sensor` | `°C` (`device_class: temperature`) | Målt ovntemperatur (typisk kun aktiv når ovnen er tændt/opvarmet). |
| **Måltemperatur** | `Cooking.Oven.Option.SetpointTemperature` / `Cooking.Oven.Status.Cavity.001.SetpointTemperature` | `number` / `sensor` | `°C` (`min`/`max`/`step` fra profil, typisk 30–300 °C) | Skrivbar `number` når ovnen tillader det (`Option`), ellers read-only `sensor`. |
| **Stegetermometer** | `Cooking.Oven.Status.CurrentMeatprobeTemperature` *(el. `Cavity.001.*`)*, `Cooking.Oven.Option.MeatProbeTemperature`, `Cooking.Oven.Status.MeatprobePlugged` | `sensor` / `number` / `binary_sensor` | `°C` / `plug` | Aktiveret i vores `mapping.yaml`; kun til stede hvis modellen har stegetermometer i profilen. |
| **Program (valgt / aktivt)** | `BSH.Common.Root.SelectedProgram`, `BSH.Common.Root.ActiveProgram` | `select` / `sensor` | Programnavne (f.eks. `3DHotAir`, `TopBottomHeating`, `PizzaSetting`, `Pyrolysis`, …) + `None` når inaktiv | Syntetiske knapper `Start program` og `Stop program` oprettes automatisk. |
| **Resttid & fremdrift** | `BSH.Common.Option.RemainingProgramTime`, `BSH.Common.Option.Duration`, `BSH.Common.Option.ProgramProgress`, `BSH.Common.Option.StartInRelative` | `sensor` / `number` | `s` (`duration`) / `%` | `RemainingProgramTime` er resttid i sekunder (HA viser den formateret som varighed). |
| **Forvarmning** | `Cooking.Oven.Option.FastPreHeat`, `Cooking.Oven.Event.PreheatFinished` / `RegularPreheatFinished` | `switch` / `binary_sensor` | `true`/`false` / `Present`/`Off` | Viser/styrer hurtig forvarmning. |
| **Dørstatus** | `BSH.Common.Status.DoorState` *(el. `Cavity.001.DoorState`)* | `sensor` (`enum`) | `Open`, `Closed`, `Locked` | `enum`-sensor bevarer `Locked`-tilstanden under pyrolyse. |
| **Ovnlys** | `BSH.Common.Status.InteriorIlluminationActive` (status)<br>`Cooking.Oven.Setting.OvenLightDuringOperation` / `Cooking.Oven.Setting.CavityIllumination` / `Cooking.Oven.Setting.Light.Cavity.001.Power` (styring) | `binary_sensor` (`light`)<br>`switch` | `true`/`false` | Bridgen har ikke `light`-platform; styrings-entiteten bliver derfor en `switch` (kan evt. konverteres til `light` i HA via Helper). |
| **Fjernstyring & sikkerhed** | `BSH.Common.Status.RemoteControlStartAllowed`, `BSH.Common.Status.RemoteControlActive`, `BSH.Common.Status.LocalControlActive`, `BSH.Common.Status.LastRemoteStartRelease` | `binary_sensor` / `sensor` | `true`/`false` | Se **Fjernstart-forbehold** nedenfor. |

### Fjernstart-forbehold for `HB876GDS6S`
1. **Fysisk godkendelse / Remote Start:** På Siemens-ovne skal fjernstart normalt aktiveres fysisk på ovnens betjeningspanel (eller stå til *Permanent Remote Start* i ovnens menu, hvis firmwaren understøtter det, jf. `BSH.Common.Setting.RemoteControlLevel` / `BSH.Common.Event.ConfirmPermanentRemoteStart`).
2. **Afvisning ved manglende tilladelse:** Hvis `BSH.Common.Status.RemoteControlStartAllowed` er `false` (f.eks. efter at ovndøren er åbnet og lukket igen uden genaktivering af Remote Start, eller under visse sikkerhedstilstande), afviser ovnen programstart med en fejlkode (`537`–`539`, klassificeret som `remote-control-off` i bridgen).
3. **To-trins opsætning ved start fra HA:** `go-homeconnect2mqtt` sender `StartProgram` uden indlejrede options. I HA-automatiseringer bør du derfor:
   1. Vælge program via `select.*_selected_program`
   2. Vente kort eller sætte `number.*_setpoint_temperature` / `number.*_duration` (hvis skrivbare før start)
   3. Kontrollere at `binary_sensor.*_remote_control_start_allowed` er `on` og `DoorState` er `Closed`
   4. Trykke `button.*_start_program` (og evt. justere temperatur/varighed efter start, hvis firmwaren først åbner skrivevinduet `access: readwrite` efter start).
4. **Pyrolyse & børnesikring:** Hvis `BSH.Common.Setting.ChildLock` er aktiv eller døren er `Locked` (under/lige efter pyrolyse), er start og døråbning blokeret af ovnens firmware.

---

## 3. Induktionskogeplade — Siemens iQ700 `EX877LYV1E/01`

Baseret på sammenligning med `Asmir1975/homeconnect_direct`-fixturen `ex851lyv5e_hob.json` (samme Siemens iQ700 `LYV`-generation) eksponerer en iQ700-kogeplade primært **telemetri pr. kogezone** og globale indstillinger.

| Kategori | Home Connect Feature | HA Platform | Enhed / Værdier | Noter |
|---|---|---|---|---|
| **Overordnet drift & strøm** | `BSH.Common.Status.OperationState`, `BSH.Common.Setting.PowerState` | `sensor` (`enum`) / `select` | `Inactive`, `Ready`, `Run` / `Off`, `Standby`, `On` | På `EX851LYV5E`/`EX877HVC1E` er `PowerState` typisk **`read`-only** (kan kun aflæses, ikke tændes eksternt). |
| **Kogezoner (hovedzoner)** | `Cooking.Hob.Status.Zone.<Z>.*` hvor `<Z>` typisk er `100` (Forrest venstre), `200` (Bagest venstre), `300` (Bagest højre), `400` (Forrest højre), samt flex/combi `120` og `340` | `sensor` | — | Vores `config/mapping.yaml` aktiverer disse zoner i `curated` mode (upstream har alle zoner som `enabled_by_default: false`). |
| — Zone-status & drift | `.State`, `.OperationState` | `sensor` (`enum`) | `NotSelectable`, `Off`, `Active`, `Inactive`, `Ready`, `Run` | Viser om zonen er aktiv eller har gryde/effekt. |
| — Effekttrin & sensorer | `.PowerLevel`, `.FryingSensorLevel`, `.CookingSensorLevel` | `sensor` (`enum`) | f.eks. `Off`, `KeepWarm`, `10`..`95`/`Boost`, `Level01`.. | `CookingSensorLevel` er tilføjet i vores `mapping.yaml`. |
| — Temperatur & timer | `.CurrentTemperature`, `.RemainingProgramTime`, `.Duration` | `sensor` | `°C` / `s` | Viser evt. zone-timer og sensortemperatur. |
| **Sikkerhed & betjening** | `BSH.Common.Setting.ChildLock`, `BSH.Common.Status.WipeProtectionActive`, `BSH.Common.Status.LocalControlActive` | `switch` / `binary_sensor` | `true`/`false` | `WipeProtectionActive` er fremhævet i vores `mapping.yaml`. |
| **Emhætte-kobling & indstillinger** | `Cooking.Hob.Setting.HoodAutomaticStart`, `HoodAfterRun`, `HoodAutomaticLightOn/Off`, `Cooking.Hob.Setting.AutomaticTimer`, `BuzzerBeepLevel` | `select` / `number` | div. | Afhængigt af om din model har cookConnect-emhætteindstillinger. |

### Sikkerhedsbegrænsninger for `EX877LYV1E/01` (VIGTIGT)
1. **Ingen fjernstart af varmezoner:** Af brand- og personsikkerhedsmæssige årsager tillader Bosch/Siemens Home Connect-protokollen **ikke**, at en induktionskogeplade tændes eller får varmezoner startet udefra uden fysisk betjening på pladen.
   - Reference-data (`ex851lyv5e_hob.json`) viser, at både `BSH.Common.Root.ActiveProgram` og `BSH.Common.Setting.PowerState` har `access: "read"`.
   - `Cooking.Hob.Status.Zone.*` er udelukkende read-only status-entiteter.
2. **Kendt upstream-quirk (`Start program` / `Stop program` knapper):** `go-homeconnect2mqtt` (`v0.25.0`) opretter automatisk syntetiske `button.*_start_program` og `button.*_stop_program` knapper, så snart en profil har `ActiveProgram`/`SelectedProgram` — også selvom de kun er read-only på kogepladen.
   - **Anbefaling:** Deaktivér eller skjul `Start program` (og evt. `Selected program`) for `siemens_hob_ex877lyv1e` direkte i Home Assistants enhedsside, så ingen dashboard-knap fejlagtigt antyder fjernstart af kogepladen.
   - Brug kogeplade-integrationen til **telemetri og sikkerhedsovervågning** (f.eks. advarsel hvis kogepladen stadig kører når alle forlader hjemmet, visning af aktive zoner/resttid, styring af børnesikring hvis `ChildLock` er skrivbar, eller automatisk tænding af emhætte/lys baseret på `OperationState == Run`).
3. **Extension-zoner uden aktivitet (`121`, `201`, `301`, `341`):** Ligesom `homeconnect_direct` observerer på `EX851LYV5E`, kan flex-induktionsplader eksponere underzoner i profilen, der aldrig modtager værdier eller står som `NotSelectable`. Disse er bevidst holdt som `enabled_by_default: false` i `config/mapping.yaml` for at undgå støj i HA.
