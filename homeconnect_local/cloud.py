"""Built-in Home Connect Profile Downloader & one-time Cloud OAuth PKCE engine.

Ported natively into Home Connect Local Server from the workflow of
bruestel/homeconnect-profile-downloader and hcpy, supporting EU/NA/CN regions,
demo filtering, persistent backup ZIP / hcpy JSON generation, and direct
appliance onboarding.
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
import time
from base64 import urlsafe_b64decode, urlsafe_b64encode
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, unquote, urlencode, urlparse
from zipfile import ZIP_DEFLATED, ZipFile

import requests
from Crypto.Hash import SHA256
from Crypto.Random import get_random_bytes

from .crypto import HomeConnectError, SECRET_REDACTOR
from .xml_parser import infer_category, parse_xml_pair

logger = logging.getLogger(__name__)

HC_APP_ID = "9B75AC9EC512F36C84256AC47D813E2C1DD0D6520DF774B020E1E6E2EB29B1F3"
HC_REDIRECT_URI = "hcauth://auth/prod"
HC_SCOPE = (
    "Control DeleteAppliance IdentifyAppliance Images Monitor "
    "ReadAccount ReadOrigApi Settings WriteAppliance WriteOrigApi"
)

REGIONS: Dict[str, Dict[str, str]] = {
    "EU": {
        "label": "Europe (EU)",
        "oauth_base": "https://api.home-connect.com/security/oauth/",
        "asset_base": "https://eu.services.home-connect.com/",
    },
    "NA": {
        "label": "North America (NA)",
        "oauth_base": "https://api-rna.home-connect.com/security/oauth/",
        "asset_base": "https://na.services.home-connect.com/",
    },
    "CN": {
        "label": "Greater China (CN)",
        "oauth_base": "https://api.home-connect.cn/security/oauth/",
        "asset_base": "https://cn.services.home-connect.cn/",
    },
}

VALID_TARGETS = ("homeconnect_local_hass", "homeconnectdirect", "hcpy")

# Short-lived PKCE verifier cache keyed by OAuth state
_PENDING_OAUTH: Dict[str, Dict[str, Any]] = {}
_PENDING_TTL = 1800


def _b64_nopad(data: bytes) -> str:
    return re.sub(r"=", "", urlsafe_b64encode(data).decode("utf-8"))


def _b64url_decode(data: str) -> bytes:
    return urlsafe_b64decode(data + ("=" * (-len(data) % 4)))


def _prune_pending() -> None:
    now = time.time()
    expired = [k for k, v in _PENDING_OAUTH.items() if now - v["created_at"] > _PENDING_TTL]
    for k in expired:
        _PENDING_OAUTH.pop(k, None)


def normalize_region(region: Optional[str]) -> str:
    r = (region or "EU").strip().upper()
    if r not in REGIONS:
        raise HomeConnectError(f"Unsupported Home Connect region: {region}", code="invalid_region")
    return r


def normalize_target(target: Optional[str]) -> str:
    t = (target or "homeconnect_local_hass").strip().lower()
    if t not in VALID_TARGETS:
        return "homeconnect_local_hass"
    return t


def get_profiles_dir(db_path: str) -> Path:
    """Return directory inside /data for downloaded profile ZIP / JSON backups."""
    base = Path(db_path).resolve().parent if db_path and db_path != ":memory:" else Path("/tmp/hc-profiles")
    pdir = base / "profiles"
    pdir.mkdir(parents=True, exist_ok=True)
    return pdir


def safe_profile_path(profiles_dir: Path, filename: str) -> Path:
    """Resolve filename safely inside profiles_dir (prevents path traversal)."""
    clean = os.path.basename((filename or "").strip())
    if not clean or clean in (".", "..") or "/" in filename or "\\" in filename:
        raise HomeConnectError("Invalid profile filename", status_code=400, code="invalid_filename")
    if not (clean.lower().endswith(".zip") or clean.lower().endswith(".json")):
        raise HomeConnectError("Only .zip and .json profile files are supported", status_code=400, code="invalid_filename")
    resolved = (profiles_dir / clean).resolve()
    if resolved.parent != profiles_dir.resolve():
        raise HomeConnectError("Invalid profile path", status_code=400, code="invalid_filename")
    return resolved


def list_saved_profiles(profiles_dir: Path) -> List[Dict[str, Any]]:
    """List saved profile ZIP and hcpy JSON backups newest-first."""
    if not profiles_dir.exists():
        return []
    entries: List[Dict[str, Any]] = []
    for p in profiles_dir.iterdir():
        if not p.is_file():
            continue
        low = p.name.lower()
        if not (low.endswith(".zip") or low.endswith(".json")):
            continue
        st = p.stat()
        entries.append(
            {
                "filename": p.name,
                "size_bytes": st.st_size,
                "kind": "hcpy" if low.endswith(".json") else "zip",
                "modified_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
                "_mtime": st.st_mtime,
            }
        )
    entries.sort(key=lambda item: item["_mtime"], reverse=True)
    for item in entries:
        item.pop("_mtime", None)
    return entries


def start_cloud_oauth(region: str = "EU", target: str = "homeconnect_local_hass") -> Dict[str, Any]:
    """Generate a Home Connect OAuth PKCE authorize URL and store the verifier by state."""
    _prune_pending()
    reg = normalize_region(region)
    tgt = normalize_target(target)
    oauth_base = REGIONS[reg]["oauth_base"]

    verifier = _b64_nopad(get_random_bytes(32))
    challenge = _b64_nopad(SHA256.new(verifier.encode("utf-8")).digest())
    state = _b64_nopad(urlsafe_b64encode(get_random_bytes(16)))
    nonce = _b64_nopad(urlsafe_b64encode(get_random_bytes(16)))

    _PENDING_OAUTH[state] = {
        "verifier": verifier,
        "region": reg,
        "target": tgt,
        "created_at": time.time(),
    }

    query = {
        "response_type": "code",
        "prompt": "login",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "client_id": HC_APP_ID,
        "scope": HC_SCOPE,
        "nonce": nonce,
        "state": state,
        "redirect_uri": HC_REDIRECT_URI,
    }
    return {
        "state": state,
        "region": reg,
        "target": tgt,
        "regions": [{"id": k, "label": v["label"]} for k, v in REGIONS.items()],
        "authorize_url": oauth_base + "authorize?" + urlencode(query),
    }


def _extract_code_and_state(redirect_url: str, fallback_state: Optional[str]) -> tuple[str, str]:
    """Extract OAuth code & state from hcauth:// URL, console error log text, or bare code."""
    raw = (redirect_url or "").strip()
    m = re.search(r"hcauth://[^\s'\"<>]+", raw)
    if m:
        raw = m.group(0)
    if "code=" in raw:
        if not raw.startswith(("hcauth://", "http://", "https://")):
            raw = "hcauth://auth/prod?" + raw.lstrip("?&")
        parsed = urlparse(raw)
        qs = parse_qs(parsed.query)
        code = unquote((qs.get("code") or [""])[0])
        state = unquote((qs.get("state") or [fallback_state or ""])[0])
        if code:
            return code, state
    if raw and fallback_state:
        return unquote(raw), fallback_state
    raise HomeConnectError(
        "Could not find 'code=' in the pasted text. Copy the hcauth://auth/prod?code=... URL from F12 Console or Network.",
        code="invalid_oauth_redirect",
    )


def _kebab_type(app_type: str) -> str:
    return re.sub(r"([a-z])([A-Z])", r"\1-\2", app_type or "appliance").lower()


def _save_bruestel_zip(
    profiles_dir: Path,
    target: str,
    meta: Dict[str, Any],
    iddf_zip_bytes: bytes,
    timestamp_tag: str,
) -> str:
    """Create a homeconnect-profile-downloader compatible ZIP archive in profiles_dir."""
    file_prefix = "homeconnectdirect" if target == "homeconnectdirect" else "homeconnect-local-hass"
    type_slug = _kebab_type(meta.get("type", "appliance"))
    brand_slug = (meta.get("brand") or "siemens").lower()
    vib_slug = (meta.get("vib") or meta.get("type") or "device").lower()
    mac_slug = (meta.get("mac") or meta.get("haId") or "000000000000").replace("-", "").replace(":", "").lower()
    fname = f"{file_prefix}-{type_slug}-{brand_slug}-{vib_slug}-{mac_slug}_{timestamp_tag}.zip"
    out_path = safe_profile_path(profiles_dir, fname)

    out_buf = io.BytesIO()
    with ZipFile(out_buf, "w", compression=ZIP_DEFLATED) as out_zf:
        if iddf_zip_bytes:
            with ZipFile(io.BytesIO(iddf_zip_bytes), "r") as in_zf:
                for info in in_zf.infolist():
                    out_zf.writestr(info.filename, in_zf.read(info.filename))
        out_zf.writestr(f"{meta['haId']}.json", json.dumps(meta, indent=2))

    out_path.write_bytes(out_buf.getvalue())
    return out_path.name


def _save_hcpy_json(
    profiles_dir: Path,
    hcpy_entries: List[Dict[str, Any]],
    timestamp_tag: str,
) -> str:
    fname = f"hcpy-devices_{timestamp_tag}.json"
    out_path = safe_profile_path(profiles_dir, fname)
    out_path.write_text(json.dumps(hcpy_entries, indent=2), encoding="utf-8")
    return out_path.name


def complete_cloud_oauth(
    redirect_url: str,
    state: Optional[str] = None,
    region: Optional[str] = None,
    target: Optional[str] = None,
    profiles_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Exchange OAuth code, fetch keys + IDDF XMLs, filter demos, and optionally save backup archives."""
    code, resolved_state = _extract_code_and_state(redirect_url, state)
    pending = _PENDING_OAUTH.pop(resolved_state, None)
    if not pending:
        raise HomeConnectError(
            "OAuth session expired or state mismatch. Click '1. Start Home Connect Login' again.",
            code="oauth_state_missing",
        )

    reg = normalize_region(region or pending.get("region"))
    tgt = normalize_target(target or pending.get("target"))
    oauth_base = REGIONS[reg]["oauth_base"]
    preferred_asset = REGIONS[reg]["asset_base"]

    token_resp = requests.post(
        oauth_base + "token",
        data={
            "grant_type": "authorization_code",
            "client_id": HC_APP_ID,
            "code_verifier": pending["verifier"],
            "code": code,
            "redirect_uri": HC_REDIRECT_URI,
        },
        timeout=20,
    )
    if token_resp.status_code != 200:
        raise HomeConnectError(
            f"Home Connect token exchange failed (HTTP {token_resp.status_code}): {token_resp.text[:250]}",
            code="oauth_token_failed",
        )

    access_token = token_resp.json().get("access_token")
    if not access_token:
        raise HomeConnectError("Home Connect token response missing access_token", code="oauth_token_failed")

    try:
        payload_b64 = access_token.split(".")[1]
        subject = json.loads(_b64url_decode(payload_b64)).get("sub")
    except Exception as exc:
        raise HomeConnectError(f"Could not decode Home Connect JWT: {exc}", code="oauth_jwt_error") from exc

    headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}
    asset_candidates = [preferred_asset] + [
        info["asset_base"] for info in REGIONS.values() if info["asset_base"] != preferred_asset
    ]
    base_url = None
    appliances_data = None
    last_status = None
    for candidate in asset_candidates:
        r = requests.get(f"{candidate}api/account/v2/accounts/{subject}/paired-appliances", headers=headers, timeout=20)
        last_status = r.status_code
        if r.status_code == 200:
            base_url = candidate
            appliances_data = r.json()
            break

    if not base_url or not appliances_data:
        hint = " Try switching region (EU/NA/CN)." if last_status == 401 else ""
        raise HomeConnectError(
            f"Could not retrieve paired appliances from Home Connect Cloud (HTTP {last_status}).{hint}",
            code="cloud_fetch_failed",
        )

    all_apps = appliances_data.get("appliances", [])
    if not all_apps:
        raise HomeConnectError("No appliances found on this Home Connect account.", code="no_appliances")

    real_apps = [a for a in all_apps if not a.get("isDemo")]
    skipped_demo = len(all_apps) - len(real_apps)
    if not real_apps:
        raise HomeConnectError(
            "Only demo appliances were found on this account (demo appliances do not support local LAN control).",
            code="only_demo_appliances",
        )

    ts_tag = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    created_iso = datetime.now(timezone.utc).astimezone().isoformat()
    profiles: List[Dict[str, Any]] = []
    saved_files: List[str] = []
    hcpy_entries: List[Dict[str, Any]] = []

    for app in real_apps:
        haid = app.get("haId", "")
        brand = app.get("brand", "Siemens")
        app_type = app.get("haType", "Appliance")
        vib = app.get("vib") or app_type
        enumber = app.get("enumber") or vib
        serial_no = app.get("serialNumber") or ""
        mac = app.get("mac") or ""

        enc_r = requests.get(
            f"{base_url}api/appliance/v2/appliances/{haid}/encryption-information",
            headers=headers,
            timeout=20,
        )
        if enc_r.status_code != 200:
            logger.warning("Skipping encryption fetch for %s: HTTP %s", haid, enc_r.status_code)
            continue
        enc_info = enc_r.json()
        aes = enc_info.get("aes")
        tls = enc_info.get("tls")
        if aes and aes.get("key"):
            conn_type = "AES"
            psk64 = aes.get("key", "")
            iv64 = aes.get("iv", "")
        elif tls and tls.get("key"):
            conn_type = "TLS"
            psk64 = tls.get("key", "")
            iv64 = ""
        else:
            logger.warning("Skipping %s: no AES/TLS keys in encryption response", haid)
            continue

        SECRET_REDACTOR.register(psk64, iv64)

        iddf_r = requests.get(f"{base_url}api/iddf/v1/iddf/{haid}", headers={"Authorization": f"Bearer {access_token}"}, timeout=30)
        iddf_bytes = b""
        features: Dict[str, Any] = {}
        desc: Dict[str, Any] = {}
        if iddf_r.status_code == 200:
            iddf_bytes = iddf_r.content
            zf = ZipFile(io.BytesIO(iddf_bytes))
            fm_name = next((n for n in zf.namelist() if n.endswith("_FeatureMapping.xml")), None)
            dd_name = next((n for n in zf.namelist() if n.endswith("_DeviceDescription.xml")), None)
            if fm_name and dd_name:
                parsed = parse_xml_pair(zf.read(fm_name), zf.read(dd_name))
                features = parsed.get("features") or {}
                desc = parsed.get("description") or {}

        if profiles_dir is not None and tgt != "hcpy":
            meta = {
                "haId": haid,
                "type": app_type,
                "serialNumber": serial_no,
                "brand": brand.upper() if brand else brand,
                "vib": vib,
                "mac": mac,
                "featureMappingFileName": f"{haid}_FeatureMapping.xml",
                "deviceDescriptionFileName": f"{haid}_DeviceDescription.xml",
                "created": created_iso,
                "connectionType": conn_type,
                "key": psk64,
            }
            if conn_type == "AES":
                meta["iv"] = iv64
            saved_files.append(_save_bruestel_zip(profiles_dir, tgt, meta, iddf_bytes, ts_tag))

        if profiles_dir is not None and tgt == "hcpy":
            hcpy_entry: Dict[str, Any] = {
                "name": app_type.lower(),
                "host": f"{brand}-{app_type}-{haid}" if conn_type == "TLS" else haid,
                "key": psk64,
                "description": desc,
                "features": features,
            }
            if conn_type == "AES":
                hcpy_entry["iv"] = iv64
            hcpy_entries.append(hcpy_entry)

        profiles.append(
            {
                "haid": haid,
                "host": "",
                "name": f"{brand} {vib}" if vib else f"{brand} {app_type}",
                "brand": brand,
                "type": app_type,
                "model": desc.get("model") or vib,
                "vib": vib,
                "enumber": enumber,
                "category": infer_category(app_type),
                "connection_type": conn_type,
                "psk64": psk64,
                "iv64": iv64,
                "features": features,
            }
        )

    if profiles_dir is not None and tgt == "hcpy" and hcpy_entries:
        saved_files.append(_save_hcpy_json(profiles_dir, hcpy_entries, ts_tag))

    if not profiles:
        raise HomeConnectError("No compatible appliances with encryption keys returned", code="no_appliances")

    return {
        "profiles": profiles,
        "saved_files": saved_files,
        "skipped_demo": skipped_demo,
    }
