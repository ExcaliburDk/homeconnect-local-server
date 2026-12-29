"""Coordinator tying together appliance workers, SQLite persistence, MQTT discovery, and SSE."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional, Set

from .crypto import HomeConnectError, SECRET_REDACTOR
from .database import Database
from .device import HCApplianceSession
from .mqtt_bridge import MQTTBridge
from .translations import classify_program, translate_program_name
from .xml_parser import infer_category

logger = logging.getLogger(__name__)


def _extract_summary_fields(state: Dict[str, Any], features: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """Build normalized oven / hob / general telemetry fields for UI and history."""
    op_state = state.get("BSH.Common.Status.OperationState") or state.get("Cooking.Oven.Status.Cavity.001.OperationState")
    power_state = state.get("BSH.Common.Setting.PowerState")
    door_state = state.get("BSH.Common.Status.DoorState") or state.get("Cooking.Oven.Status.Cavity.001.DoorState")
    active_prog = state.get("BSH.Common.Root.ActiveProgram") or state.get("Cooking.Oven.Status.Cavity.001.ActiveProgram")
    selected_prog = state.get("BSH.Common.Root.SelectedProgram") or state.get("Cooking.Oven.Status.Cavity.001.SelectedProgram")

    rem_sec = state.get("BSH.Common.Option.RemainingProgramTime")
    if rem_sec is None:
        rem_sec = state.get("Cooking.Oven.Status.Cavity.001.RemainingProgramTime")
    dur_sec = state.get("BSH.Common.Option.Duration")
    if dur_sec is None:
        dur_sec = state.get("Cooking.Oven.Status.Cavity.001.Duration")
    progress = state.get("BSH.Common.Option.ProgramProgress")
    if progress is None:
        progress = state.get("Cooking.Oven.Status.Cavity.001.ProgramProgress")

    cur_temp = state.get("Cooking.Oven.Status.CurrentCavityTemperature")
    if cur_temp is None:
        cur_temp = state.get("Cooking.Oven.Status.Cavity.001.CurrentTemperature")
    target_temp = state.get("Cooking.Oven.Option.SetpointTemperature")
    if target_temp is None:
        target_temp = state.get("Cooking.Oven.Status.Cavity.001.SetpointTemperature")
    meat_temp = state.get("Cooking.Oven.Status.CurrentMeatprobeTemperature")
    if meat_temp is None:
        meat_temp = state.get("Cooking.Oven.Status.Cavity.001.CurrentMeatprobeTemperature")

    light_on = state.get("BSH.Common.Status.InteriorIlluminationActive")
    light_setting = None
    for cand in (
        "Cooking.Oven.Setting.OvenLightDuringOperation",
        "Cooking.Oven.Setting.Light.Cavity.001.Power",
        "Cooking.Oven.Setting.CavityIllumination",
    ):
        if cand in state or any(f.get("name") == cand for f in features.values()):
            light_setting = cand
            if light_on is None and cand in state:
                light_on = state[cand]
            break

    # Extract hob zones (100, 120, 200, 300, 340, 400, etc.)
    zones: Dict[str, Dict[str, Any]] = {}
    for key, val in state.items():
        m = re.match(r"^Cooking\.Hob\.Status\.Zone\.(\d+)\.(.+)$", key)
        if not m:
            continue
        zid, prop = m.group(1), m.group(2)
        z = zones.setdefault(zid, {"zone_id": zid})
        z[prop] = val

    # Sort zones numerically and drop unselectable extension zones unless active
    zone_list = []
    for zid in sorted(zones.keys(), key=lambda x: int(x)):
        z = zones[zid]
        if z.get("State") == "NotSelectable" and z.get("PowerLevel") in (None, "Off") and z.get("OperationState") in (None, "Inactive"):
            continue
        zone_list.append(z)

    # Available programs list for controls (Heating Modes first, translated to English)
    programs: List[Dict[str, Any]] = []
    for uid_str, feat in features.items():
        if feat.get("kind") == "program" and feat.get("available", True) and feat.get("name"):
            fname = feat["name"]
            prio, grp, _ = classify_program(fname)
            programs.append(
                {
                    "uid": int(uid_str),
                    "name": fname,
                    "raw_label": fname.split(".")[-1],
                    "label": translate_program_name(fname),
                    "group": grp,
                    "priority": prio,
                }
            )
    programs.sort(key=lambda p: (p["priority"], p["label"]))

    active_clean = None if active_prog in (None, "None", 0, "0") else active_prog
    selected_clean = None if selected_prog in (None, "None", 0, "0") else selected_prog

    active_events = [
        {"name": f["name"], "label": f["name"].split(".")[-1], "state": state.get(f["name"])}
        for f in features.values()
        if f.get("kind") == "event" and state.get(f.get("name")) in ("Present", "Confirmed")
    ]
    power_feat = next((f for f in features.values() if f.get("name") == "BSH.Common.Setting.PowerState"), None)
    power_options = list((power_feat or {}).get("values", {}).values())
    has_feat = {f.get("name") for f in features.values()}

    return {
        "OperationState": op_state,
        "PowerState": power_state,
        "PowerOptions": power_options,
        "DoorState": door_state,
        "ActiveProgram": active_clean,
        "SelectedProgram": selected_clean,
        "ActiveProgramLabel": translate_program_name(active_clean) if active_clean else None,
        "SelectedProgramLabel": translate_program_name(selected_clean) if selected_clean else None,
        "RemainingSeconds": rem_sec,
        "ElapsedSeconds": state.get("BSH.Common.Option.ElapsedProgramTime"),
        "DurationSeconds": dur_sec,
        "StartInRelativeSeconds": state.get("BSH.Common.Option.StartInRelative"),
        "ProgressPercent": progress,
        "AlarmClockSeconds": state.get("BSH.Common.Setting.AlarmClock"),
        "AlarmClockSupported": "BSH.Common.Setting.AlarmClock" in has_feat,
        "CurrentTemperature": cur_temp,
        "TargetTemperature": target_temp,
        "MeatprobeTemperature": meat_temp,
        "MeatprobePlugged": state.get("Cooking.Oven.Status.MeatprobePlugged") or state.get("Cooking.Oven.Status.Cavity.001.MeatprobePlugged"),
        "MeatProbeTarget": state.get("Cooking.Oven.Option.MeatProbeTemperature"),
        "MeatProbeTargetSupported": "Cooking.Oven.Option.MeatProbeTemperature" in has_feat,
        "FastPreHeat": state.get("Cooking.Oven.Option.FastPreHeat"),
        "FastPreHeatSupported": "Cooking.Oven.Option.FastPreHeat" in has_feat,
        "BridgeZoneMode": state.get("Cooking.Hob.Setting.BridgeZoneMode"),
        "BridgeZoneSupported": "Cooking.Hob.Setting.BridgeZoneMode" in has_feat,
        "RemoteControlStartAllowed": state.get("BSH.Common.Status.RemoteControlStartAllowed"),
        "RemoteControlActive": state.get("BSH.Common.Status.RemoteControlActive"),
        "LocalControlActive": state.get("BSH.Common.Status.LocalControlActive"),
        "ChildLock": state.get("BSH.Common.Setting.ChildLock"),
        "WipeProtectionActive": state.get("BSH.Common.Status.WipeProtectionActive"),
        "InteriorLightOn": light_on,
        "LightSettingFeature": light_setting,
        "ActiveEvents": active_events,
        "Zones": zone_list,
        "Programs": programs,
    }


class HomeConnectLocalAPI:
    """Central runtime manager for appliances, MQTT bridge, history, and SSE."""

    def __init__(self, db_path: str, *, purge_history_days: int = 30) -> None:
        self.db = Database(db_path)
        self.purge_history_days = purge_history_days
        self.sessions: Dict[int, HCApplianceSession] = {}
        self._active_runs: Dict[int, Dict[str, Any]] = {}
        self._last_history_ts: Dict[int, float] = {}
        self.last_update: Optional[float] = None
        self.event_listeners: Set[asyncio.Queue] = set()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._bg_task: Optional[asyncio.Task] = None

        self.mqtt = MQTTBridge(
            on_command=self._handle_mqtt_command,
            on_ha_birth=self._publish_all_discovery,
        )
        self.mqtt.configure(self.get_mqtt_settings())

    def get_mqtt_settings(self) -> Dict[str, Any]:
        return {
            "mqtt_enabled": self.db.get_setting("mqtt_enabled", os.getenv("MQTT_ENABLED", "true")),
            "mqtt_host": self.db.get_setting("mqtt_host", os.getenv("MQTT_HOST", "10.0.0.181")),
            "mqtt_port": self.db.get_setting("mqtt_port", os.getenv("MQTT_PORT", "1883")),
            "mqtt_username": self.db.get_setting("mqtt_username", os.getenv("MQTT_USERNAME", "")),
            "mqtt_password": self.db.get_setting("mqtt_password", os.getenv("MQTT_PASSWORD", "")),
            "mqtt_topic": self.db.get_setting("mqtt_topic", os.getenv("MQTT_TOPIC", "homeconnect")),
            "hass_prefix": self.db.get_setting("hass_prefix", os.getenv("HASS_PREFIX", "homeassistant")),
            "hass_discovery": self.db.get_setting("hass_discovery", os.getenv("HASS_DISCOVERY", "curated")),
        }

    def update_mqtt_settings(self, cfg: Dict[str, Any]) -> Dict[str, Any]:
        for k in ("mqtt_enabled", "mqtt_host", "mqtt_port", "mqtt_username", "mqtt_password", "mqtt_topic", "hass_prefix", "hass_discovery"):
            if k in cfg and cfg[k] is not None:
                self.db.set_setting(k, str(cfg[k]))
        resolved = self.get_mqtt_settings()
        self.mqtt.configure(resolved)
        self.mqtt.start()
        self._publish_all_discovery()
        return resolved

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        for app in self.db.list_appliances():
            SECRET_REDACTOR.register(app.get("psk64"), app.get("iv64"))
            if app.get("enabled", True):
                self._start_session(app)
        self.mqtt.start()
        self._bg_task = asyncio.create_task(self._maintenance_loop())

    async def cleanup(self) -> None:
        if self._bg_task and not self._bg_task.done():
            self._bg_task.cancel()
        for sess in list(self.sessions.values()):
            sess.stop()
        self.sessions.clear()
        self.mqtt.stop()
        self.db.close()

    async def _maintenance_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(300)
                if self.purge_history_days > 0:
                    self.db.purge_old_history(self.purge_history_days)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.debug("Maintenance loop error: %s", exc)

    def _start_session(self, app: Dict[str, Any]) -> HCApplianceSession:
        app_id = int(app["id"])
        if app_id in self.sessions:
            self.sessions[app_id].update_config(app)
            return self.sessions[app_id]
        sess = HCApplianceSession(
            app,
            on_state_change=self._on_appliance_state_change,
            on_connection_change=self._on_appliance_connection_change,
        )
        self.sessions[app_id] = sess
        sess.start()
        return sess

    def add_or_update_appliance(self, data: Dict[str, Any]) -> Dict[str, Any]:
        slug = re.sub(r"[^a-z0-9_]+", "_", (data.get("slug") or data.get("name") or data["haid"]).lower()).strip("_")
        data["slug"] = slug or f"hc_{data['haid'][-6:]}"
        data["category"] = data.get("category") or infer_category(data.get("type"))
        saved = self.db.upsert_appliance(data)
        SECRET_REDACTOR.register(saved.get("psk64"), saved.get("iv64"))
        self._start_session(saved)
        self.mqtt.publish_discovery(saved)
        self._emit_sse({"type": "device_update", "device_id": saved["id"]})
        return self.get_device_view(saved["id"])  # type: ignore[return-value]

    def update_appliance_settings(self, app_id: int, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        updated = self.db.update_appliance(app_id, fields)
        if not updated:
            return None
        if app_id in self.sessions:
            self.sessions[app_id].update_config(updated)
        self.mqtt.publish_discovery(updated)
        self._emit_sse({"type": "device_update", "device_id": app_id})
        return self.get_device_view(app_id)

    def delete_appliance(self, app_id: int) -> bool:
        sess = self.sessions.pop(app_id, None)
        if sess:
            sess.stop()
        ok = self.db.delete_appliance(app_id)
        if ok:
            self._emit_sse({"type": "device_update", "device_id": app_id})
        return ok

    def _on_appliance_connection_change(self, app_id: int, conn_state: str, err: Optional[str]) -> None:
        self.last_update = time.time()
        app = self.db.get_appliance(app_id)
        if not app:
            return
        online = conn_state == "connected"
        self.db.update_status_meta(app_id, last_error=err, last_seen=time.time() if online else None)
        any_online = any(s.connected for s in self.sessions.values())
        self.mqtt.publish_bridge_info(any_online=any_online)
        self.mqtt.publish_device_availability(app["haid"], online, conn_state)
        if online:
            self.mqtt.publish_discovery(app)
            sess = self.sessions.get(app_id)
            if sess:
                self.mqtt.publish_feature_states(app["haid"], sess.snapshot_state())
        self._emit_sse({"type": "device_update", "device_id": app_id})

    def _on_appliance_state_change(self, app_id: int, changed: Dict[str, Any]) -> None:
        self.last_update = time.time()
        app = self.db.get_appliance(app_id)
        sess = self.sessions.get(app_id)
        if not app or not sess:
            return
        self.mqtt.publish_feature_states(app["haid"], changed)
        full_state = sess.snapshot_state()
        summary = _extract_summary_fields(full_state, sess.features)

        # Track cycle runs
        op = summary.get("OperationState")
        if op == "Run" and app_id not in self._active_runs:
            self._active_runs[app_id] = {
                "started_at": time.time(),
                "program": summary.get("ActiveProgram") or summary.get("SelectedProgram") or "Program",
                "target_temperature": summary.get("TargetTemperature"),
            }
        elif op in ("Finished", "Inactive", "Ready", "Aborting") and app_id in self._active_runs:
            run_info = self._active_runs.pop(app_id)
            self.db.record_run(
                app_id,
                program=summary.get("ActiveProgram") or run_info["program"],
                started_at=run_info["started_at"],
                ended_at=time.time(),
                outcome="aborted" if op == "Aborting" else "completed",
                target_temperature=summary.get("TargetTemperature") or run_info.get("target_temperature"),
            )

        # Record history point (rate-limited to at most once every 30s unless major state change)
        last_h = self._last_history_ts.get(app_id, 0.0)
        if time.time() - last_h >= 30 or "BSH.Common.Status.OperationState" in changed:
            self._last_history_ts[app_id] = time.time()
            self.db.add_history(
                app_id,
                operation_state=summary.get("OperationState"),
                program=summary.get("ActiveProgram") or summary.get("SelectedProgram"),
                progress_percent=summary.get("ProgressPercent"),
                current_temperature=summary.get("CurrentTemperature"),
                target_temperature=summary.get("TargetTemperature"),
                door_state=summary.get("DoorState"),
            )

        self._emit_sse({"type": "device_update", "device_id": app_id})

    def _publish_all_discovery(self) -> None:
        any_online = any(s.connected for s in self.sessions.values())
        self.mqtt.publish_bridge_info(any_online=any_online)
        for app in self.db.list_appliances():
            self.mqtt.publish_discovery(app)
            sess = self.sessions.get(int(app["id"]))
            if sess:
                self.mqtt.publish_device_availability(app["haid"], sess.connected, sess.connection_state)
                self.mqtt.publish_feature_states(app["haid"], sess.snapshot_state())

    def _handle_mqtt_command(self, haid: str, feature_path: str, payload: str) -> None:
        app = self.db.get_appliance_by_haid(haid)
        if not app:
            logger.warning("MQTT command for unknown haId %s", haid)
            return
        sess = self.sessions.get(int(app["id"]))
        if not sess:
            return
        val: Any = payload
        if payload.startswith("{"):
            try:
                parsed = json.loads(payload)
                if isinstance(parsed, dict) and "val" in parsed:
                    val = parsed["val"]
            except Exception:
                pass
        try:
            if feature_path == "_control/start_program":
                sess.start_program()
            elif feature_path == "_control/stop_program":
                sess.stop_program()
            else:
                feature_name = feature_path.replace("/", ".")
                sess.write_value(feature_name, val)
        except Exception as exc:
            logger.warning("MQTT command %s/%s=%r failed: %s", haid, feature_path, payload, exc)

    def _emit_sse(self, event: Dict[str, Any]) -> None:
        if not self._loop or self._loop.is_closed():
            return
        for q in list(self.event_listeners):
            try:
                self._loop.call_soon_threadsafe(q.put_nowait, event)
            except Exception:
                pass

    def get_session(self, app_id: int) -> HCApplianceSession:
        sess = self.sessions.get(app_id)
        if not sess:
            raise HomeConnectError(f"Appliance {app_id} not found", status_code=404, code="device_not_found")
        return sess

    def get_device_view(self, app_id: int) -> Optional[Dict[str, Any]]:
        app = self.db.get_appliance(app_id)
        if not app:
            return None
        sess = self.sessions.get(app_id)
        state = sess.snapshot_state() if sess else {}
        features = sess.features if sess else app.get("features") or {}
        summary = _extract_summary_fields(state, features)
        return {
            "device_id": app["id"],
            "endpoint": app["slug"],
            "name": app["name"],
            "haid": app["haid"],
            "brand": app["brand"],
            "type": app["appliance_type"],
            "model": app["model"],
            "vib": app["vib"],
            "enumber": app["enumber"],
            "category": app["category"],
            "host": app["host"],
            "connection_type": app["connection_type"],
            "connected": sess.connected if sess else False,
            "connection_state": sess.connection_state if sess else "offline",
            "last_error": sess.last_error if sess else app.get("last_error"),
            "last_seen": app.get("last_seen"),
            "device_info": sess.device_info if sess else {},
            "state": summary,
            "feature_count": len(features),
        }

    def get_all_device_views(self) -> List[Dict[str, Any]]:
        views = []
        for app in self.db.list_appliances():
            v = self.get_device_view(int(app["id"]))
            if v:
                views.append(v)
        return views
