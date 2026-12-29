"""MQTT bridge + Home Assistant Device Auto-Discovery for Home Connect appliances."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from typing import Any, Callable, Dict, Optional

import paho.mqtt.client as mqtt

from .__version__ import __version__
from .crypto import SECRET_REDACTOR

logger = logging.getLogger(__name__)

# Curated primary features enabled by default in Home Assistant (including HB876GDS6S & EX877LYV1E/01)
CURATED_FEATURES: Dict[str, Dict[str, Any]] = {
    "BSH.Common.Setting.PowerState": {"name": "Power", "enabled": True},
    "BSH.Common.Status.OperationState": {"name": "Operation state", "device_class": "enum", "enabled": True},
    "BSH.Common.Status.DoorState": {"name": "Door", "device_class": "enum", "enabled": True},
    "BSH.Common.Root.SelectedProgram": {"name": "Selected program", "enabled": True},
    "BSH.Common.Root.ActiveProgram": {"name": "Active program", "enabled": True},
    "BSH.Common.Option.RemainingProgramTime": {"name": "Remaining program time", "device_class": "duration", "unit": "s", "enabled": True},
    "BSH.Common.Option.ElapsedProgramTime": {"name": "Elapsed program time", "device_class": "duration", "unit": "s", "enabled": True},
    "BSH.Common.Option.Duration": {"name": "Duration", "device_class": "duration", "unit": "s", "enabled": True},
    "BSH.Common.Option.ProgramProgress": {"name": "Program progress", "unit": "%", "enabled": True},
    "BSH.Common.Option.StartInRelative": {"name": "Start in", "device_class": "duration", "unit": "s", "enabled": True},
    "BSH.Common.Option.FinishInRelative": {"name": "Finish in", "device_class": "duration", "unit": "s", "enabled": True},
    "BSH.Common.Setting.AlarmClock": {"name": "Kitchen timer", "device_class": "duration", "unit": "s", "enabled": True},
    "BSH.Common.Event.AlarmClockElapsed": {"name": "Kitchen timer elapsed", "device_class": "sound", "enabled": True},
    "BSH.Common.Command.AcknowledgeEvent": {"name": "Acknowledge event", "enabled": True},
    "BSH.Common.Status.RemoteControlStartAllowed": {"name": "Remote start allowed", "enabled": True},
    "BSH.Common.Status.RemoteControlActive": {"name": "Remote control active", "enabled": True},
    "BSH.Common.Status.LocalControlActive": {"name": "Local control active", "enabled": True},
    "BSH.Common.Status.InteriorIlluminationActive": {"name": "Interior illumination", "device_class": "light", "enabled": True},
    "BSH.Common.Setting.ChildLock": {"name": "Child lock", "enabled": True},
    "BSH.Common.Status.WipeProtectionActive": {"name": "Wipe protection", "enabled": True},
    "BSH.Common.Event.ProgramFinished": {"name": "Program finished", "enabled": True},
    "BSH.Common.Event.ProgramAborted": {"name": "Program aborted", "device_class": "problem", "enabled": True},
    # Oven (flat + Cavity.001)
    "Cooking.Oven.Status.CurrentCavityTemperature": {"name": "Current temperature", "device_class": "temperature", "unit": "°C", "enabled": True},
    "Cooking.Oven.Status.Cavity.001.CurrentTemperature": {"name": "Current temperature", "device_class": "temperature", "unit": "°C", "enabled": True},
    "Cooking.Oven.Option.SetpointTemperature": {"name": "Setpoint temperature", "device_class": "temperature", "unit": "°C", "enabled": True},
    "Cooking.Oven.Status.Cavity.001.SetpointTemperature": {"name": "Setpoint temperature", "device_class": "temperature", "unit": "°C", "enabled": True},
    "Cooking.Oven.Status.Cavity.001.DoorState": {"name": "Oven door", "device_class": "enum", "enabled": True},
    "Cooking.Oven.Status.Cavity.001.OperationState": {"name": "Oven operation state", "device_class": "enum", "enabled": True},
    "Cooking.Oven.Status.Cavity.001.RemainingProgramTime": {"name": "Oven remaining time", "device_class": "duration", "unit": "s", "enabled": True},
    "Cooking.Oven.Status.Cavity.001.ProgramProgress": {"name": "Oven progress", "unit": "%", "enabled": True},
    "Cooking.Oven.Option.FastPreHeat": {"name": "Fast pre-heat", "enabled": True},
    "Cooking.Oven.Option.PyrolysisLevel": {"name": "Pyrolysis level", "enabled": True},
    "Cooking.Oven.Setting.ButtonTones": {"name": "Button tones", "enabled": True},
    "Cooking.Oven.Setting.OvenLightDuringOperation": {"name": "Oven light during operation", "enabled": True},
    "Cooking.Oven.Setting.CavityIllumination": {"name": "Cavity illumination", "enabled": True},
    "Cooking.Oven.Setting.Light.Cavity.001.Power": {"name": "Oven light", "enabled": True},
    "Cooking.Oven.Status.CurrentMeatprobeTemperature": {"name": "Meat probe temperature", "device_class": "temperature", "unit": "°C", "enabled": True},
    "Cooking.Oven.Status.Cavity.001.CurrentMeatprobeTemperature": {"name": "Meat probe temperature", "device_class": "temperature", "unit": "°C", "enabled": True},
    "Cooking.Oven.Option.MeatProbeTemperature": {"name": "Meat probe target", "device_class": "temperature", "unit": "°C", "enabled": True},
    "Cooking.Oven.Status.MeatprobePlugged": {"name": "Meat probe plugged", "device_class": "plug", "enabled": True},
    "Cooking.Oven.Status.Cavity.001.MeatprobePlugged": {"name": "Meat probe plugged", "device_class": "plug", "enabled": True},
    "Cooking.Oven.Event.PreheatFinished": {"name": "Preheat finished", "enabled": True},
    "Cooking.Oven.Event.RegularPreheatFinished": {"name": "Regular preheat finished", "enabled": True},
    "Cooking.Oven.Event.Cavity.001.PreheatFinished": {"name": "Preheat finished", "enabled": True},
    # Hob safe settings
    "Cooking.Hob.Setting.BridgeZoneMode": {"name": "Bridge zones", "enabled": True},
    "Cooking.Hob.Setting.AutomaticTimer": {"name": "Automatic switch-off timer", "device_class": "duration", "unit": "min", "enabled": True},
    "Cooking.Hob.Setting.BuzzerBeepLevel": {"name": "Buzzer beep level", "enabled": True},
}

# Hob main zones (100, 200, 300, 400) + flex/combi zones (120, 340)
_HOB_PRIMARY_ZONES = {"100", "120", "200", "300", "340", "400"}
_HOB_PRIMARY_SUFFIXES = {
    "State": ("State", "enum", None),
    "OperationState": ("Operation state", "enum", None),
    "PowerLevel": ("Power level", "enum", None),
    "FryingSensorLevel": ("Frying sensor", "enum", None),
    "CookingSensorLevel": ("Cooking sensor", "enum", None),
    "CurrentTemperature": ("Temperature", "temperature", "°C"),
    "RemainingProgramTime": ("Remaining time", "duration", "s"),
    "ElapsedProgramTime": ("Elapsed time", "duration", "s"),
    "Duration": ("Duration", "duration", "s"),
}

_CONTENT_TYPE_MAP = {
    "temperatureCelsius": ("temperature", "°C"),
    "temperatureFahrenheit": ("temperature", "°F"),
    "percent": (None, "%"),
    "timeSpan": ("duration", "s"),
    "dbm": ("signal_strength", "dBm"),
    "rpm": (None, "rpm"),
    "power": ("power", "W"),
    "energy": ("energy", "Wh"),
    "weight": ("weight", "g"),
}


def _slugify(value: str) -> str:
    s = (value or "").lower()
    s = s.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss").replace("æ", "ae").replace("ø", "oe").replace("å", "aa")
    s = re.sub(r"[^a-z0-9]+", "_", s).strip("_")
    return s or "appliance"


def _humanize_leaf(feature_name: str) -> str:
    leaf = feature_name.split(".")[-1]
    return re.sub(r"([a-z])([A-Z])", r"\1 \2", leaf).strip()


def _feature_topic_path(feature_name: str) -> str:
    return feature_name.replace(".", "/")


class MQTTBridge:
    """Publishes Home Connect state & Home Assistant Device Discovery to an MQTT broker."""

    def __init__(
        self,
        *,
        on_command: Callable[[str, str, str], None],
        on_ha_birth: Optional[Callable[[], None]] = None,
    ) -> None:
        self._on_command = on_command
        self._on_ha_birth = on_ha_birth
        self._lock = threading.RLock()
        self._client: Optional[mqtt.Client] = None
        self._connected = False
        self._last_error: Optional[str] = None

        self.enabled: bool = True
        self.host: str = "10.0.0.181"
        self.port: int = 1883
        self.username: str = ""
        self.password: str = ""
        self.base_topic: str = "homeconnect"
        self.hass_prefix: str = "homeassistant"
        self.discovery_mode: str = "curated"

        self._published_discovery_topics: set[str] = set()
        self._last_values: Dict[str, str] = {}

    def configure(self, cfg: Dict[str, Any]) -> None:
        with self._lock:
            self.enabled = str(cfg.get("mqtt_enabled", True)).lower() in ("1", "true", "yes")
            self.host = (cfg.get("mqtt_host") or "10.0.0.181").strip()
            self.port = int(cfg.get("mqtt_port") or 1883)
            self.username = (cfg.get("mqtt_username") or "").strip()
            self.password = cfg.get("mqtt_password") or ""
            self.base_topic = (cfg.get("mqtt_topic") or "homeconnect").strip().strip("/")
            self.hass_prefix = (cfg.get("hass_prefix") or "homeassistant").strip().strip("/")
            mode = (cfg.get("hass_discovery") or "curated").strip().lower()
            self.discovery_mode = mode if mode in ("curated", "full") else "curated"
            SECRET_REDACTOR.register(self.password)

    def start(self) -> None:
        self.stop()
        if not self.enabled or not self.host:
            self._connected = False
            return

        client = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2, client_id="homeconnect-local-server")
        if self.username or self.password:
            client.username_pw_set(self.username, self.password)

        client.will_set(f"{self.base_topic}/connected", payload="0", qos=1, retain=True)

        def on_connect(cli: mqtt.Client, _userdata: Any, _flags: Any, reason_code: Any, _props: Any = None) -> None:
            if reason_code == 0:
                self._connected = True
                self._last_error = None
                logger.info("Connected to MQTT broker %s:%s", self.host, self.port)
                cli.subscribe(f"{self.base_topic}/set/#", qos=1)
                cli.subscribe(f"{self.hass_prefix}/status", qos=1)
                self.publish_bridge_info(any_online=False)
                if self._on_ha_birth:
                    threading.Thread(target=self._on_ha_birth, daemon=True).start()
            else:
                self._connected = False
                self._last_error = f"MQTT connect rejected: {reason_code}"
                logger.warning(self._last_error)

        def on_disconnect(_cli: mqtt.Client, _userdata: Any, _flags: Any, reason_code: Any, _props: Any = None) -> None:
            self._connected = False
            if reason_code != 0:
                self._last_error = f"Disconnected ({reason_code})"

        def on_message(_cli: mqtt.Client, _userdata: Any, msg: mqtt.MQTTMessage) -> None:
            payload = msg.payload.decode("utf-8", errors="replace").strip()
            if msg.topic == f"{self.hass_prefix}/status":
                if payload.lower() == "online" and self._on_ha_birth:
                    threading.Thread(target=self._on_ha_birth, daemon=True).start()
                return
            if msg.retain:
                return
            prefix = f"{self.base_topic}/set/"
            if not msg.topic.startswith(prefix):
                return
            rel = msg.topic[len(prefix) :]
            parts = rel.split("/", 1)
            if len(parts) != 2:
                return
            haid, feature_path = parts
            self._on_command(haid, feature_path, payload)

        client.on_connect = on_connect
        client.on_disconnect = on_disconnect
        client.on_message = on_message
        self._client = client
        try:
            client.connect_async(self.host, self.port, keepalive=60)
            client.loop_start()
        except Exception as exc:
            self._last_error = str(exc)
            logger.warning("MQTT connect error: %s", exc)

    def stop(self) -> None:
        with self._lock:
            cli = self._client
            self._client = None
            if cli:
                try:
                    if self._connected:
                        cli.publish(f"{self.base_topic}/connected", "0", qos=1, retain=True)
                    cli.loop_stop()
                    cli.disconnect()
                except Exception:
                    pass
            self._connected = False

    def status(self) -> Dict[str, Any]:
        return {
            "enabled": self.enabled,
            "connected": self._connected,
            "host": self.host,
            "port": self.port,
            "base_topic": self.base_topic,
            "hass_prefix": self.hass_prefix,
            "discovery_mode": self.discovery_mode,
            "discovery_devices": len(self._published_discovery_topics),
            "last_error": self._last_error,
        }

    def publish_bridge_info(self, *, any_online: bool) -> None:
        if not self._client or not self._connected:
            return
        self._client.publish(f"{self.base_topic}/connected", "2" if any_online else "1", qos=1, retain=True)
        info = {
            "name": "homeconnect-local-server",
            "version": __version__,
            "spec": "mqtt-smarthome-2.0",
            "hass_discovery": self.discovery_mode,
        }
        self._client.publish(f"{self.base_topic}/info", json.dumps(info), qos=1, retain=True)

    def publish_device_availability(self, haid: str, online: bool, conn_state: str) -> None:
        if not self._client or not self._connected:
            return
        ts = int(time.time() * 1000)
        self._client.publish(
            f"{self.base_topic}/status/{haid}/online",
            json.dumps({"val": online, "ts": ts, "lc": ts}),
            qos=0,
            retain=True,
        )
        self._client.publish(
            f"{self.base_topic}/status/{haid}/connection_state",
            json.dumps({"val": conn_state, "ts": ts, "lc": ts}),
            qos=0,
            retain=True,
        )

    def publish_feature_states(self, haid: str, values: Dict[str, Any]) -> None:
        if not self._client or not self._connected:
            return
        ts = int(time.time() * 1000)
        for feat_name, val in values.items():
            topic = f"{self.base_topic}/status/{haid}/{_feature_topic_path(feat_name)}"
            serialized = json.dumps({"val": val, "ts": ts, "lc": ts})
            if self._last_values.get(topic) == serialized:
                continue
            self._last_values[topic] = serialized
            self._client.publish(topic, serialized, qos=0, retain=True)

    def _classify_feature(self, feat: Dict[str, Any], app_type: str) -> Optional[Dict[str, Any]]:
        kind = feat.get("kind", "status")
        name = feat.get("name", "")
        if kind in ("program", "protection_port") or not name:
            return None

        writable = str(feat.get("access", "read")).lower() in ("readwrite", "writeonly")
        is_enum = isinstance(feat.get("values"), dict) and len(feat["values"]) > 0
        proto = feat.get("protocol_type", "String")
        ctype = feat.get("content_type", "string")
        is_hob = app_type.lower() in ("hob", "cooktop")

        # Determine HA platform
        if kind == "command":
            platform = "button"
        elif kind == "event":
            platform = "binary_sensor"
        elif kind == "active_program":
            platform = "sensor"
        elif kind == "selected_program":
            platform = "select" if (writable and is_enum and not is_hob) else "sensor"
        elif is_enum:
            platform = "select" if writable else "sensor"
        elif proto == "Boolean":
            platform = "switch" if writable else "binary_sensor"
        elif proto in ("Integer", "Float"):
            platform = "number" if writable else "sensor"
        else:
            platform = "sensor"

        # Determine curation (enabled by default vs long tail)
        override = CURATED_FEATURES.get(name, {})
        enabled = override.get("enabled", False)
        friendly = override.get("name") or _humanize_leaf(name)
        dc = override.get("device_class")
        unit = override.get("unit")

        m_zone = re.match(r"^Cooking\.Hob\.Status\.Zone\.(\d+)\.([A-Za-z0-9_]+)$", name)
        if m_zone:
            zone_id, suffix = m_zone.group(1), m_zone.group(2)
            if zone_id in _HOB_PRIMARY_ZONES and suffix in _HOB_PRIMARY_SUFFIXES:
                s_label, s_dc, s_unit = _HOB_PRIMARY_SUFFIXES[suffix]
                friendly = f"Zone {zone_id} {s_label}"
                dc = dc or s_dc
                unit = unit or s_unit
                enabled = True

        if self.discovery_mode == "curated" and not enabled:
            return None

        if dc is None and is_enum and platform == "sensor":
            dc = "enum"
        elif dc is None and not is_enum and ctype in _CONTENT_TYPE_MAP:
            dc, c_unit = _CONTENT_TYPE_MAP[ctype]
            unit = unit or c_unit

        # HA platform schema safety
        if platform != "sensor" and dc == "enum":
            dc = None
        if platform not in ("sensor", "number"):
            unit = None
        if platform == "sensor" and dc == "enum":
            unit = None

        return {
            "platform": platform,
            "name": friendly,
            "device_class": dc,
            "unit": unit,
            "writable": writable and platform in ("switch", "select", "number", "button"),
            "enabled": enabled,
            "is_enum": is_enum,
            "feat": feat,
        }

    def build_discovery_bundle(self, appliance: Dict[str, Any]) -> Dict[str, Any]:
        """Build Home Assistant Device Discovery document for one appliance."""
        haid = appliance["haid"]
        slug = appliance.get("slug") or _slugify(appliance["name"])
        app_type = appliance.get("type") or appliance.get("appliance_type") or "Appliance"
        is_hob = app_type.lower() in ("hob", "cooktop")
        id_prefix = f"homeconnect_{slug}"

        availability = [
            {
                "topic": f"{self.base_topic}/connected",
                "value_template": "{{ 'online' if value in ['1', '2', 'online'] else 'offline' }}",
                "payload_available": "online",
                "payload_not_available": "offline",
            },
            {
                "topic": f"{self.base_topic}/status/{haid}/online",
                "value_template": "{{ 'online' if value_json.val else 'offline' }}",
                "payload_available": "online",
                "payload_not_available": "offline",
            },
        ]

        components: Dict[str, Any] = {}
        features = appliance.get("features") or {}
        has_writable_program = False

        for uid_str, feat in features.items():
            name = feat.get("name", "")
            if feat.get("kind") in ("active_program", "selected_program"):
                if str(feat.get("access", "read")).lower() in ("readwrite", "writeonly"):
                    has_writable_program = True

            meta = self._classify_feature(feat, app_type)
            if not meta:
                continue

            platform = meta["platform"]
            fkey = _slugify(name)
            comp: Dict[str, Any] = {
                "platform": platform,
                "unique_id": f"{id_prefix}_{fkey}",
                "default_entity_id": f"{platform}.{slug}_{fkey}",
                "name": meta["name"],
                "availability": availability,
                "availability_mode": "all",
            }
            if not meta["enabled"]:
                comp["enabled_by_default"] = False
            if meta["device_class"]:
                comp["device_class"] = meta["device_class"]
            if meta["unit"]:
                comp["unit_of_measurement"] = meta["unit"]

            state_topic = f"{self.base_topic}/status/{haid}/{_feature_topic_path(name)}"
            cmd_topic = f"{self.base_topic}/set/{haid}/{_feature_topic_path(name)}"

            if platform == "button":
                comp["command_topic"] = cmd_topic
                comp["payload_press"] = "true"
            else:
                comp["state_topic"] = state_topic
                comp["value_template"] = "{{ value_json.val }}"

            if meta["writable"] and platform in ("switch", "select", "number"):
                comp["command_topic"] = cmd_topic

            if platform == "switch":
                comp["payload_on"] = "true"
                comp["payload_off"] = "false"
                comp["value_template"] = "{{ 'true' if value_json.val else 'false' }}"
            elif platform == "binary_sensor":
                if feat.get("kind") == "event":
                    comp["payload_on"] = "Present"
                    comp["payload_off"] = "Off"
                else:
                    comp["payload_on"] = "true"
                    comp["payload_off"] = "false"
                    comp["value_template"] = "{{ 'true' if value_json.val else 'false' }}"
            elif platform in ("select", "sensor") and meta["is_enum"]:
                opts = sorted({str(v) for v in (feat.get("values") or {}).values()})
                if feat.get("kind") in ("active_program", "selected_program"):
                    opts = ["None"] + [o for o in opts if o != "None"]
                if opts:
                    comp["options"] = opts
                elif platform == "sensor":
                    comp.pop("device_class", None)
            elif platform == "number":
                if feat.get("min") is not None:
                    comp["min"] = feat["min"]
                if feat.get("max") is not None:
                    comp["max"] = feat["max"]
                if feat.get("step") is not None and float(feat["step"]) >= 0.001:
                    comp["step"] = feat["step"]

            components[fkey] = comp

        # Synthetic Start/Stop buttons ONLY for non-Hob appliances with writable programs!
        if not is_hob and has_writable_program:
            for ctrl_key, ctrl_name in (("start_program", "Start program"), ("stop_program", "Stop program")):
                components[ctrl_key] = {
                    "platform": "button",
                    "unique_id": f"{id_prefix}_{ctrl_key}",
                    "default_entity_id": f"button.{slug}_{ctrl_key}",
                    "name": ctrl_name,
                    "command_topic": f"{self.base_topic}/set/{haid}/_control/{ctrl_key}",
                    "payload_press": "PRESS",
                    "availability": availability,
                    "availability_mode": "any",
                }

        return {
            "device": {
                "identifiers": [id_prefix],
                "manufacturer": appliance.get("brand", "Siemens"),
                "model": appliance.get("model") or appliance.get("vib") or app_type,
                "name": appliance["name"],
            },
            "origin": {
                "name": "Home Connect Local Server",
                "sw_version": __version__,
            },
            "components": components,
        }

    def publish_discovery(self, appliance: Dict[str, Any]) -> int:
        if not self._client or not self._connected:
            return 0
        slug = appliance.get("slug") or _slugify(appliance["name"])
        topic = f"{self.hass_prefix}/device/{slug}/config"
        doc = self.build_discovery_bundle(appliance)
        if not doc["components"]:
            return 0
        self._client.publish(topic, json.dumps(doc), qos=1, retain=True)
        self._published_discovery_topics.add(topic)
        logger.info("Published HA discovery bundle %s (%d components)", topic, len(doc["components"]))
        return len(doc["components"])
