# Enheds-onboarding, nøgler & netværk/VLAN

Home Connect-enheder udleverer **ikke** deres krypteringsnøgler eller profil-XML over LAN. De hentes **én gang** fra Home Connect-skyen, hvorefter hele driften kører 100 % lokalt uden internet- eller sky-afhængighed.

---

## 1. Hent profiler og nøgler (engangs-login)

Anbefalet værktøj: **[Home Connect Profile Downloader](https://github.com/bruestel/homeconnect-profile-downloader)** (alternativt `hcpy2-0/hcpy`'s `hc-login.py --browser`, hvis man foretrækker CLI med browser-redirect til `hcauth://auth`).

### Trin-for-trin med Home Connect Profile Downloader
1. Sørg for, at både **HB876GDS6S** (ovn) og **EX877LYV1E/01** (kogeplade) er parret med din Home Connect-konto og forbundet til dit lokale Wi-Fi.
2. Kør *Home Connect Profile Downloader* på din arbejdsstation, og log ind med din Home Connect-konto (løs evt. SingleKey ID-login/CAPTCHA i browseren).
3. Vælg eksportformatet **`openHAB`**.
4. Gem den resulterende ZIP-fil (f.eks. `homeconnect-profiles.zip`) lokalt i `./profiles/` (mappen er gitignored).
   - ZIP-filen indeholder for hver enhed tre filer:
     - `<haId>.json` (indeholder `connectionType`, `key`/`psk64`, evt. `iv`/`iv64`, samt metadata)
     - `<haId>_DeviceDescription.xml`
     - `<haId>_FeatureMapping.xml`

> **Sikkerhed:** ZIP-filen og `<haId>.json` indeholder dine private enhedsnøgler. Commit dem **aldrig** til Git, og del dem ikke offentligt.

---

## 2. Pars ZIP-filen med `hc-util` (via Docker)

`hc-util` er indbygget i samme Docker-image som bridgen og konverterer ZIP-arkivet til JSON-enhedsbeskrivelser + et `devices.yaml`-udkast:

```sh
docker compose run --rm \
  --entrypoint /app/hc-util \
  -v "$(pwd)/profiles:/config/profiles" \
  homeconnect2mqtt \
  parse /config/profiles/homeconnect-profiles.zip --out /config/profiles
```

Kommandoen gør to ting:
1. Skriver `./profiles/<haId>.json` for hver registreret enhed (indeholder parset XML + `haId` — **ingen** `psk64`/`iv64`-nøgler i selve beskrivelses-JSON'en, hvis genereret som cached description, men selve det rå `.json` i ZIP'en har nøglerne).
2. Udskriver et YAML-snippet til `stdout` med `haid`, `connection_type`, `psk64` og (for AES) `iv64`.

> **Bemærk om skrivetilladelser på Linux:** Hvis `./profiles` ejes af din bruger (f.eks. UID `1000`), så sæt `BRIDGE_UID=1000` og `BRIDGE_GID=1000` i `.env` (eller kør med `--user "$(id -u):$(id -g)"`) når du kører `hc-util parse`.

---

## 3. Opret `secrets/devices.yaml` sikkert

1. Kopiér skabelonen:
   ```sh
   cp secrets/devices.yaml.example secrets/devices.yaml
   chmod 600 secrets/devices.yaml
   ```
2. Indsæt `haid`, `connection_type`, `psk64` og evt. `iv64` fra `hc-util parse`-outputtet for begge enheder.
3. Sæt `description:` til `./profiles/<haId>.json` (relativt til containerens `working_dir: /config`, hvor `./profiles` er mountet på `/config/profiles`).
4. Verificér at `git status` **ikke** viser `.env`, `secrets/devices.yaml` eller filer i `profiles/`.

### Hvad betyder `connection_type` (`AES` vs. `TLS`)?
- **`AES`**: Nyere enheder taler app-lags AES-256-CBC + HMAC over `ws://<IP>:80/homeconnect`. Kræver både `psk64` og `iv64`.
- **`TLS`**: Ældre enheder taler TLS 1.2 med Pre-Shared Key (TLS-PSK) over `wss://<IP>:443/homeconnect`. Kræver kun `psk64` (`iv64` udelades).
- Brug præcis den `connection_type`, som `hc-util parse` udskriver fra din enheds profil-ZIP (skal verificeres på din faktiske hardware).

---

## 4. Statisk IP / DNS & VLAN-/subnet-krav

### Statisk IP eller internt DNS-navn (påkrævet)
Containeren har **ingen** mDNS-resolver (`Avahi` mangler i Alpine-imaget). Derfor virker `.local`-navne (`<haId>.local` eller `SIEMENS-Oven-<haId>.local`) ikke inde i containeren.
- Opret en **fast DHCP-reservation** i din router/DHCP-server for både `HB876GDS6S` og `EX877LYV1E/01` (eller opret interne DNS A-records på dit LAN).
- Indtast de faste IP-adresser i `host:`-feltet i `secrets/devices.yaml`.

### VLAN, routing og firewall-regler

| Scenarie | Krav |
|---|---|
| **Samme L2-subnet / VLAN** | Bridge-host og hvidevarer kan nå hinanden direkte. Ingen særlige firewall-regler ud over standard LAN-kommunikation. |
| **Separat IoT-VLAN (L3-routing)** | Routing mellem server-VLAN (Docker-host) og IoT-VLAN skal være aktiveret. **mDNS-repeater er ikke nødvendig**, når du bruger faste IP-adresser i `secrets/devices.yaml`. |
| **Firewall-regler (IoT-VLAN isoleret)** | 1. **Tillad** fra `Docker-host IP` -> `HB876GDS6S IP` på **TCP/80** (AES) og/eller **TCP/443** (TLS-PSK) + etableret returtrafik (`ESTABLISHED,RELATED`).<br>2. **Tillad** fra `Docker-host IP` -> `EX877LYV1E/01 IP` på **TCP/80** og/eller **TCP/443** + etableret returtrafik.<br>3. **Tillad** fra `Docker-host IP` -> `MQTT-broker IP` på **TCP/1883** (eller **TCP/8883** for MQTTS).<br>4. *(Valgfrit – 100 % offline)*: Når profilerne én gang er hentet, kan du i routerens firewall **blokere al internetadgang (WAN)** for de to hvidevarers IP'er (overvej også i `BSH.Common.Setting.AllowBackendConnection` at sætte sky-forbindelsen fra, hvis ønsket). Bemærk dog at enheden selv kan logge/vise et blinkende Wi-Fi-/cloud-ikon eller stoppe firmware-opdateringer, hvis WAN blokeres permanent. |
| **Docker netværks-mode** | Standard `bridge`-netværk i `docker-compose.yml` er tilstrækkeligt ved fast IP (hverken `network_mode: host` eller multicast/mDNS behøves). |
