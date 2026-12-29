"""Parsers for Home Connect Profile Downloader ZIPs (openHAB), hcpy devices.json, and XML pairs."""

from __future__ import annotations

import io
import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional
from zipfile import ZipFile

from .crypto import HomeConnectError

# Home Connect refCID -> (protocol_type, content_type) based on go-homeconnect2mqtt 02-data-model
_REFCID_MAP: Dict[int, tuple[str, str]] = {
    0x01: ("Boolean", "boolean"),
    0x02: ("Integer", "integer"),
    0x03: ("Integer", "enumeration"),
    0x06: ("String", "dateTime"),
    0x07: ("Float", "temperatureCelsius"),
    0x08: ("Float", "temperatureFahrenheit"),
    0x0A: ("String", "string"),
    0x0E: ("Float", "float"),
    0x10: ("Integer", "timeSpan"),
    0x11: ("Float", "percent"),
    0x12: ("Integer", "dbm"),
    0x13: ("Integer", "weight"),
    0x15: ("Integer", "uidValue"),
    0x17: ("String", "string"),
    0x18: ("Integer", "enumeration"),
    0x1A: ("Integer", "rpm"),
    0x1B: ("Float", "power"),
    0x1C: ("Float", "energy"),
}


def infer_category(appliance_type: Optional[str]) -> str:
    """Map Home Connect appliance type to UI icon/category slug."""
    t = (appliance_type or "").strip().lower()
    mapping = {
        "oven": "oven",
        "hob": "cooktop",
        "cooktop": "cooktop",
        "hood": "hood",
        "dishwasher": "dishwasher",
        "washer": "washer",
        "dryer": "dryer",
        "washerdryer": "washer_dryer",
        "coffeemaker": "coffee",
        "refrigerator": "fridge",
        "freezer": "freezer",
        "fridgefreezer": "fridge_freezer",
        "winecooler": "wine",
        "cleaningrobot": "vacuum",
        "warmingdrawer": "warming_drawer",
    }
    return mapping.get(t, "appliance")


def _parse_hex(value: Optional[str]) -> Optional[int]:
    if not value:
        return None
    try:
        return int(value.strip(), 16)
    except ValueError:
        return None


def _parse_num(value: Optional[str]) -> Optional[float]:
    if value is None or str(value).strip() == "":
        return None
    try:
        f = float(str(value).strip())
        return int(f) if f.is_integer() else f
    except ValueError:
        return None


def _infer_kind(tag: str, name: str) -> str:
    t = tag.lower()
    if "activeprogram" in t or name == "BSH.Common.Root.ActiveProgram":
        return "active_program"
    if "selectedprogram" in t or name == "BSH.Common.Root.SelectedProgram":
        return "selected_program"
    if "protectionport" in t:
        return "protection_port"
    if t == "program":
        return "program"
    if t == "command" or ".Command." in name:
        return "command"
    if t == "event" or ".Event." in name:
        return "event"
    if t == "setting" or ".Setting." in name:
        return "setting"
    if t == "option" or ".Option." in name:
        return "option"
    return "status"


def _local_tag(tag: str) -> str:
    _, _, local = tag.partition("}")
    return local or tag


def parse_xml_pair(features_xml: bytes | str, description_xml: bytes | str) -> Dict[str, Any]:
    """Parse FeatureMapping.xml + DeviceDescription.xml into normalized machine info & features."""
    fm_root = ET.fromstring(features_xml)
    dd_root = ET.fromstring(description_xml)

    feature_names: Dict[int, str] = {}
    errors_map: Dict[int, str] = {}
    enums_map: Dict[int, Dict[str, Any]] = {}

    for child in fm_root:
        tag = _local_tag(child.tag).lower()
        if "feature" in tag:
            for item in child:
                ref_uid = _parse_hex(item.attrib.get("refUID"))
                if ref_uid is not None and item.text:
                    feature_names[ref_uid] = item.text.strip()
        elif "error" in tag:
            for item in child:
                ref_eid = _parse_hex(item.attrib.get("refEID"))
                if ref_eid is not None and item.text:
                    errors_map[ref_eid] = item.text.strip()
        elif "enum" in tag:
            for item in child:
                enid = _parse_hex(item.attrib.get("refENID"))
                if enid is None:
                    continue
                vals: Dict[str, str] = {}
                for v in item:
                    rv = item_val = v.attrib.get("refValue")
                    if rv is not None and v.text:
                        vals[str(int(item_val.strip()))] = v.text.strip()
                enums_map[enid] = {"name": item.attrib.get("enumKey", ""), "values": vals}

    # Resolve subsetOf enum references
    for child in dd_root.iter():
        if _local_tag(child.tag).lower() == "enumerationtype":
            enid = _parse_hex(child.attrib.get("enid"))
            subset_of = _parse_hex(child.attrib.get("subsetOf"))
            if enid is not None and subset_of is not None and subset_of in enums_map:
                parent_vals = enums_map[subset_of]["values"]
                subset_vals: Dict[str, str] = {}
                for v in child:
                    rv = v.attrib.get("value")
                    if rv is not None:
                        key = str(int(rv.strip()))
                        if key in parent_vals:
                            subset_vals[key] = parent_vals[key]
                enums_map[enid] = {"name": enums_map[subset_of].get("name", ""), "values": subset_vals}

    machine_info: Dict[str, Any] = {}
    features: Dict[str, Dict[str, Any]] = {}

    def _walk(elem: ET.Element) -> None:
        tag = _local_tag(elem.tag)
        uid = _parse_hex(elem.attrib.get("uid"))
        if uid is not None:
            uid_str = str(uid)
            name = feature_names.get(uid, "")
            ref_cid = _parse_hex(elem.attrib.get("refCID"))
            proto_type, content_type = _REFCID_MAP.get(ref_cid or -1, ("String", "string"))

            enum_values: Optional[Dict[str, str]] = None
            enid = _parse_hex(elem.attrib.get("enumerationType"))
            if enid is not None and enid in enums_map:
                enum_values = dict(enums_map[enid]["values"])

            entry = features.get(uid_str, {})
            entry.update(
                {
                    "uid": uid,
                    "name": name or entry.get("name") or f"UID_{uid}",
                    "kind": _infer_kind(tag, name),
                    "access": (elem.attrib.get("access") or entry.get("access") or "read").lower(),
                    "available": str(elem.attrib.get("available", entry.get("available", "true"))).lower() != "false",
                    "execution": (elem.attrib.get("execution") or entry.get("execution") or "").lower(),
                    "protocol_type": proto_type,
                    "content_type": content_type,
                    "refCID": elem.attrib.get("refCID", entry.get("refCID")),
                    "refDID": elem.attrib.get("refDID", entry.get("refDID")),
                    "values": enum_values if enum_values is not None else entry.get("values"),
                    "min": _parse_num(elem.attrib.get("min")) if "min" in elem.attrib else entry.get("min"),
                    "max": _parse_num(elem.attrib.get("max")) if "max" in elem.attrib else entry.get("max"),
                    "step": _parse_num(elem.attrib.get("stepSize")) if "stepSize" in elem.attrib else entry.get("step"),
                    "init_value": elem.attrib.get("initValue", entry.get("init_value")),
                    "default": elem.attrib.get("default", entry.get("default")),
                }
            )
            features[uid_str] = entry

        for child in elem:
            _walk(child)

    for section in dd_root:
        stag = _local_tag(section.tag).lower()
        if stag == "description":
            for desc_el in section:
                dtag = _local_tag(desc_el.tag)
                if dtag != "pairableDeviceTypes" and desc_el.text:
                    machine_info[dtag] = desc_el.text.strip()
        else:
            _walk(section)

    # Fold program names into SelectedProgram / ActiveProgram enums
    prog_enum: Dict[str, str] = {}
    for uid_str, feat in features.items():
        if feat.get("kind") == "program" and feat.get("name"):
            prog_enum[uid_str] = feat["name"].split(".")[-1]
    if prog_enum:
        for feat in features.values():
            if feat.get("kind") in ("active_program", "selected_program") and not feat.get("values"):
                feat["values"] = dict(prog_enum)

    return {"description": machine_info, "features": features, "errors": errors_map}


def _normalize_single_hcpy_or_parsed(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize either an hcpy device dict or a go-homeconnect2mqtt description JSON."""
    desc = raw.get("description") or raw.get("info") or {}
    haid = str(raw.get("haid") or raw.get("haId") or desc.get("haId") or "").strip()
    brand = str(desc.get("brand") or raw.get("brand") or "Siemens").strip()
    app_type = str(desc.get("type") or raw.get("type") or "Appliance").strip()
    model = str(desc.get("model") or desc.get("vib") or raw.get("model") or app_type).strip()
    vib = str(desc.get("vib") or model).strip()
    enumber = str(desc.get("eNumber") or desc.get("enumber") or "").strip()

    # Keys (hcpy calls key -> psk64)
    psk64 = str(raw.get("psk64") or raw.get("key") or "").strip()
    iv64 = str(raw.get("iv64") or raw.get("iv") or "").strip()
    conn_type = str(raw.get("connection_type") or raw.get("connectionType") or ("AES" if iv64 else "TLS")).upper()
    if conn_type not in ("AES", "TLS"):
        conn_type = "AES" if iv64 else "TLS"

    features: Dict[str, Dict[str, Any]] = {}
    if isinstance(raw.get("features"), dict):
        for uid_str, feat in raw["features"].items():
            uid = int(uid_str)
            name = str(feat.get("name") or f"UID_{uid}")
            ref_cid = _parse_hex(feat.get("refCID"))
            proto, ctype = _REFCID_MAP.get(ref_cid or -1, ("String", "string"))
            features[str(uid)] = {
                "uid": uid,
                "name": name,
                "kind": feat.get("kind") or _infer_kind("", name),
                "access": str(feat.get("access") or "read").lower(),
                "available": str(feat.get("available", True)).lower() != "false",
                "execution": str(feat.get("execution") or "").lower(),
                "protocol_type": feat.get("protocol_type") or proto,
                "content_type": feat.get("content_type") or ctype,
                "values": feat.get("values"),
                "min": _parse_num(feat.get("min")),
                "max": _parse_num(feat.get("max")),
                "step": _parse_num(feat.get("stepSize") or feat.get("step")),
                "init_value": feat.get("initValue") or feat.get("init_value"),
            }
    elif isinstance(raw.get("entries"), list):
        # go-homeconnect2mqtt parsed <haId>.json
        for ent in raw["entries"]:
            uid = int(ent["uid"])
            features[str(uid)] = {
                "uid": uid,
                "name": ent.get("name") or f"UID_{uid}",
                "kind": ent.get("kind") or _infer_kind("", ent.get("name", "")),
                "access": str(ent.get("access") or "read").lower(),
                "available": bool(ent.get("available", True)),
                "execution": str(ent.get("execution") or "").lower(),
                "protocol_type": ent.get("protocol_type") or "String",
                "content_type": ent.get("content_type") or "string",
                "values": {str(k): v for k, v in (ent.get("enumeration") or {}).items()} or None,
                "min": ent.get("min"),
                "max": ent.get("max"),
                "step": ent.get("step_size") or ent.get("step"),
                "init_value": ent.get("init_value"),
            }

    host = str(raw.get("host") or "").strip()
    if not haid and host and host.isdigit():
        haid = host

    return {
        "haid": haid,
        "host": host,
        "name": str(raw.get("name") or f"{brand} {model}").strip(),
        "brand": brand,
        "type": app_type,
        "model": model,
        "vib": vib,
        "enumber": enumber,
        "category": infer_category(app_type),
        "connection_type": conn_type,
        "psk64": psk64,
        "iv64": iv64,
        "features": features,
    }


def parse_profile_zip_bytes(zip_bytes: bytes) -> List[Dict[str, Any]]:
    """Parse a Home Connect Profile Downloader (openHAB) ZIP into normalized appliance profiles."""
    try:
        zf = ZipFile(io.BytesIO(zip_bytes))
    except Exception as exc:
        raise HomeConnectError(f"Invalid ZIP archive: {exc}", code="invalid_zip") from exc

    names = zf.namelist()
    by_basename: Dict[str, str] = {Path(n).name: n for n in names if not n.endswith("/")}

    # Group by <haId> prefix
    haids: set[str] = set()
    for base in by_basename:
        if base.endswith("_DeviceDescription.xml"):
            haids.add(base[: -len("_DeviceDescription.xml")])
        elif base.endswith(".json") and not base.startswith("devices"):
            haids.add(base[:-5])

    profiles: List[Dict[str, Any]] = []
    for haid in sorted(haids):
        dd_key = by_basename.get(f"{haid}_DeviceDescription.xml")
        fm_key = by_basename.get(f"{haid}_FeatureMapping.xml")
        meta_key = by_basename.get(f"{haid}.json")

        meta: Dict[str, Any] = {}
        if meta_key:
            try:
                meta = json.loads(zf.read(meta_key).decode("utf-8"))
            except Exception:
                meta = {}

        parsed_xml: Dict[str, Any] = {"description": {}, "features": {}}
        if dd_key and fm_key:
            parsed_xml = parse_xml_pair(zf.read(fm_key), zf.read(dd_key))

        desc = parsed_xml.get("description") or {}
        conn_type = str(meta.get("connectionType") or meta.get("connection_type") or ("AES" if meta.get("iv") or meta.get("iv64") else "TLS")).upper()
        psk64 = str(meta.get("key") or meta.get("psk64") or "").strip()
        iv64 = str(meta.get("iv") or meta.get("iv64") or "").strip()
        brand = str(meta.get("brand") or desc.get("brand") or "Siemens").strip()
        app_type = str(meta.get("type") or desc.get("type") or "Appliance").strip()
        vib = str(meta.get("vib") or desc.get("vib") or desc.get("model") or app_type).strip()
        enumber = str(meta.get("eNumber") or desc.get("eNumber") or vib).strip()

        if not psk64 and not parsed_xml.get("features"):
            continue

        profiles.append(
            {
                "haid": haid,
                "host": "",
                "name": f"{brand} {vib}" if vib else f"{brand} {app_type}",
                "brand": brand,
                "type": app_type,
                "model": vib,
                "vib": vib,
                "enumber": enumber,
                "category": infer_category(app_type),
                "connection_type": conn_type,
                "psk64": psk64,
                "iv64": iv64,
                "features": parsed_xml.get("features") or {},
            }
        )

    if not profiles:
        raise HomeConnectError(
            "No Home Connect device profiles found in ZIP (expected <haId>.json + *_DeviceDescription.xml + *_FeatureMapping.xml)",
            code="empty_zip",
        )
    return profiles


def parse_json_payload(raw_bytes: bytes) -> List[Dict[str, Any]]:
    """Parse hcpy devices.json or go-homeconnect2mqtt <haId>.json."""
    try:
        data = json.loads(raw_bytes.decode("utf-8"))
    except Exception as exc:
        raise HomeConnectError(f"Invalid JSON payload: {exc}", code="invalid_json") from exc

    if isinstance(data, list):
        return [_normalize_single_hcpy_or_parsed(item) for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        if isinstance(data.get("devices"), list):
            return [_normalize_single_hcpy_or_parsed(item) for item in data["devices"] if isinstance(item, dict)]
        return [_normalize_single_hcpy_or_parsed(data)]
    raise HomeConnectError("Unsupported JSON structure", code="invalid_json")
