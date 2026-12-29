"""Local WebSocket protocol worker for a single Home Connect appliance (AES & TLS-PSK)."""

from __future__ import annotations

import copy
import json
import logging
import random
import socket
import threading
import time
from base64 import urlsafe_b64encode
from typing import Any, Callable, Dict, List, Optional

import websocket
from Crypto.Random import get_random_bytes

from .crypto import (
    AESTransportCrypto,
    HomeConnectError,
    SECRET_REDACTOR,
    create_tls_psk_context,
)

logger = logging.getLogger(__name__)


class HCApplianceSession:
    """Manages one appliance's LAN WebSocket connection, handshake, state cache, and writes."""

    def __init__(
        self,
        appliance: Dict[str, Any],
        *,
        on_state_change: Optional[Callable[[int, Dict[str, Any]], None]] = None,
        on_connection_change: Optional[Callable[[int, str, Optional[str]], None]] = None,
    ) -> None:
        self.appliance_id: int = int(appliance["id"])
        self.haid: str = appliance["haid"]
        self.name: str = appliance["name"]
        self.host: str = (appliance.get("host") or "").strip()
        self.appliance_type: str = appliance.get("type") or appliance.get("appliance_type") or "Appliance"
        self.connection_type: str = (appliance.get("connection_type") or "AES").upper()
        self.psk64: str = appliance.get("psk64") or ""
        self.iv64: str = appliance.get("iv64") or ""
        SECRET_REDACTOR.register(self.psk64, self.iv64)

        self._on_state_change = on_state_change
        self._on_connection_change = on_connection_change

        self._features_lock = threading.RLock()
        self.features: Dict[str, Dict[str, Any]] = copy.deepcopy(appliance.get("features") or {})
        self._by_name: Dict[str, str] = {}
        self._rebuild_feature_index()

        self._state_lock = threading.RLock()
        self.state: Dict[str, Any] = {}
        self.raw_state: Dict[str, Any] = {}
        self.device_info: Dict[str, Any] = {}
        self._apply_init_values()

        self.connection_state: str = "offline"
        self.last_error: Optional[str] = None
        self.connected: bool = False

        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._ws: Optional[websocket.WebSocketApp] = None
        self._crypto: Optional[AESTransportCrypto] = None
        self._session_id: Optional[int] = None
        self._tx_msg_id: int = 1
        self._services: Dict[str, int] = {}
        self._services_event = threading.Event()
        self._pending_lock = threading.Lock()
        self._pending_responses: Dict[int, tuple[threading.Event, Dict[str, Any]]] = {}

    def _rebuild_feature_index(self) -> None:
        with self._features_lock:
            self._by_name = {
                feat["name"]: uid
                for uid, feat in self.features.items()
                if feat.get("name")
            }

    def _apply_init_values(self) -> None:
        with self._features_lock, self._state_lock:
            for uid, feat in self.features.items():
                name = feat.get("name")
                init_val = feat.get("init_value")
                if not name or init_val is None:
                    continue
                vals = feat.get("values")
                if isinstance(vals, dict) and str(init_val) in vals:
                    self.state[name] = vals[str(init_val)]
                    self.raw_state[name] = init_val
                elif feat.get("protocol_type") == "Boolean":
                    bval = str(init_val).lower() in ("1", "true", "on")
                    self.state[name] = bval
                    self.raw_state[name] = bval

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name=f"hc-{self.haid}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._ws:
            try:
                self._ws.close()
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3)

    def update_config(self, appliance: Dict[str, Any]) -> None:
        changed_conn = (
            self.host != (appliance.get("host") or "").strip()
            or self.connection_type != (appliance.get("connection_type") or "AES").upper()
            or self.psk64 != (appliance.get("psk64") or "")
            or self.iv64 != (appliance.get("iv64") or "")
        )
        self.name = appliance["name"]
        self.host = (appliance.get("host") or "").strip()
        self.connection_type = (appliance.get("connection_type") or "AES").upper()
        self.psk64 = appliance.get("psk64") or ""
        self.iv64 = appliance.get("iv64") or ""
        SECRET_REDACTOR.register(self.psk64, self.iv64)
        if changed_conn and self._ws:
            try:
                self._ws.close()
            except Exception:
                pass

    def _set_conn_state(self, state: str, err: Optional[str] = None) -> None:
        self.connection_state = state
        self.last_error = err
        self.connected = state == "connected"
        if self._on_connection_change:
            self._on_connection_change(self.appliance_id, state, err)

    def _run_loop(self) -> None:
        backoff = 1.0
        while not self._stop_event.is_set():
            if not self.host:
                self._set_conn_state("offline", "No IP/host configured")
                self._stop_event.wait(5.0)
                continue
            try:
                self._set_conn_state("connecting", None)
                self._connect_once()
                backoff = 1.0
            except Exception as exc:
                err_msg = SECRET_REDACTOR.redact_text(str(exc))
                logger.warning("[%s] connection error: %s", self.name, err_msg)
                self._set_conn_state("offline", err_msg)
            if self._stop_event.is_set():
                break
            delay = min(30.0, backoff) + random.uniform(0.0, 0.5)
            self._set_conn_state("reconnecting", self.last_error)
            self._stop_event.wait(delay)
            backoff = min(30.0, backoff * 2.0)

    def _connect_once(self) -> None:
        port = 443 if self.connection_type == "TLS" else 80
        uri = f"wss://{self.host}:443/homeconnect" if port == 443 else f"ws://{self.host}:80/homeconnect"

        if self.connection_type == "AES":
            if not self.iv64:
                raise HomeConnectError("AES connection requires iv64", code="invalid_key")
            self._crypto = AESTransportCrypto(self.psk64, self.iv64)
            self._crypto.reset()
        else:
            self._crypto = None

        sock = socket.create_connection((self.host, port), timeout=10)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        if port == 443:
            ctx = create_tls_psk_context(self.psk64)
            sock = ctx.wrap_socket(sock, server_hostname=self.host)

        self._services_event.clear()
        self._services.clear()
        self._session_id = None

        def on_open(_ws: Any) -> None:
            logger.info("[%s] WebSocket connected (%s)", self.name, uri)

        def on_message(ws: Any, message: Any) -> None:
            try:
                if self._crypto is not None:
                    if isinstance(message, str):
                        raise HomeConnectError("Expected binary AES frame, received text", code="crypto_desync")
                    raw_bytes = self._crypto.decrypt(message)
                    payload_str = raw_bytes.decode("utf-8")
                else:
                    payload_str = message.decode("utf-8") if isinstance(message, (bytes, bytearray)) else str(message)
                msg = json.loads(payload_str)
                self._handle_message(msg)
            except HomeConnectError as exc:
                logger.warning("[%s] %s — closing session to resync", self.name, exc.message)
                self._set_conn_state("reconnecting", exc.message)
                ws.close()
            except Exception as exc:
                logger.debug("[%s] message parse error: %s", self.name, exc)

        def on_error(_ws: Any, error: Any) -> None:
            if error:
                self.last_error = SECRET_REDACTOR.redact_text(str(error))

        def on_close(_ws: Any, _code: Any, _msg: Any) -> None:
            self.connected = False

        self._ws = websocket.WebSocketApp(
            uri,
            socket=sock,
            on_open=on_open,
            on_message=on_message,
            on_error=on_error,
            on_close=on_close,
        )
        self._ws.run_forever(ping_interval=20, ping_timeout=10)

    def _send_raw(self, msg: Dict[str, Any]) -> None:
        if not self._ws:
            raise HomeConnectError("WebSocket is not connected", status_code=503, code="device_offline")
        payload = json.dumps(msg, separators=(",", ":"))
        if self._crypto is not None:
            self._ws.send(self._crypto.encrypt(payload), opcode=websocket.ABNF.OPCODE_BINARY)
        else:
            self._ws.send(payload)

    def _post_init_sequence(self) -> None:
        try:
            self._request("/ci/services", version=1, action="GET", timeout=10.0)
            self._services_event.set()
            if "iz" in self._services:
                self._request("/iz/info", version=self._services["iz"], action="GET", timeout=8.0)
            else:
                nonce = urlsafe_b64encode(get_random_bytes(32)).decode("utf-8").rstrip("=")
                if "ci" in self._services:
                    try:
                        self._request("/ci/authentication", version=2, action="GET", data={"nonce": nonce}, timeout=8.0)
                    except Exception:
                        pass
                    try:
                        self._request("/ci/info", version=self._services["ci"], action="GET", timeout=8.0)
                    except Exception:
                        pass

            # Signal deviceReady (NOTIFY)
            self._send_notify("/ei/deviceReady", version=self._services.get("ei", 2))

            if "ni" in self._services:
                try:
                    self._request("/ni/info", version=self._services["ni"], action="GET", timeout=8.0)
                except Exception:
                    pass

            ro_ver = self._services.get("ro", 1)
            try:
                self._request("/ro/allMandatoryValues", version=ro_ver, action="GET", timeout=10.0)
            except Exception as exc:
                logger.debug("[%s] /ro/allMandatoryValues tolerated error: %s", self.name, exc)
            try:
                self._request("/ro/allDescriptionChanges", version=ro_ver, action="GET", timeout=10.0)
            except Exception as exc:
                logger.debug("[%s] /ro/allDescriptionChanges tolerated error: %s", self.name, exc)

            self._set_conn_state("connected", None)
        except Exception as exc:
            logger.warning("[%s] post-connect init failed: %s", self.name, exc)
            if self._ws:
                self._ws.close()

    def _send_notify(self, resource: str, version: int = 1, data: Any = None) -> None:
        msg: Dict[str, Any] = {
            "sID": self._session_id,
            "msgID": self._next_msg_id(),
            "resource": resource,
            "version": version,
            "action": "NOTIFY",
        }
        if data is not None:
            msg["data"] = data if isinstance(data, list) else [data]
        self._send_raw(msg)

    def _next_msg_id(self) -> int:
        mid = self._tx_msg_id
        self._tx_msg_id += 1
        return mid

    def _request(
        self,
        resource: str,
        *,
        version: Optional[int] = None,
        action: str = "GET",
        data: Any = None,
        timeout: float = 15.0,
    ) -> Dict[str, Any]:
        if not self._ws or self._session_id is None:
            raise HomeConnectError("Appliance is not connected", status_code=503, code="device_offline")

        if version is None:
            svc = resource.split("/")[1] if "/" in resource else ""
            version = self._services.get(svc, 1)

        msg_id = self._next_msg_id()
        evt = threading.Event()
        holder: Dict[str, Any] = {}
        with self._pending_lock:
            self._pending_responses[msg_id] = (evt, holder)

        msg: Dict[str, Any] = {
            "sID": self._session_id,
            "msgID": msg_id,
            "resource": resource,
            "version": version,
            "action": action,
        }
        if data is not None:
            msg["data"] = data if isinstance(data, list) else [data]

        try:
            self._send_raw(msg)
            if not evt.wait(timeout=timeout):
                raise HomeConnectError(f"Timeout waiting for {resource}", status_code=504, code="response_timeout")
            resp = holder.get("msg") or {}
            if "code" in resp:
                code = resp["code"]
                raise HomeConnectError(
                    f"Appliance rejected {action} {resource} with code {code}",
                    status_code=409 if code == 541 else 400,
                    code=f"hc_{code}",
                )
            return resp
        finally:
            with self._pending_lock:
                self._pending_responses.pop(msg_id, None)

    def _handle_message(self, msg: Dict[str, Any]) -> None:
        resource = msg.get("resource", "")
        action = msg.get("action", "")
        version = msg.get("version", 1)
        msg_id = msg.get("msgID")

        if action == "POST" and resource == "/ei/initialValues":
            self._session_id = msg.get("sID")
            data_list = msg.get("data") or [{}]
            self._tx_msg_id = int(data_list[0].get("edMsgID", 1))
            reply = {
                "sID": self._session_id,
                "msgID": msg_id,
                "resource": resource,
                "version": version,
                "action": "RESPONSE",
                "data": [
                    {
                        "deviceType": 2 if version == 1 else "Application",
                        "deviceName": "homeconnect-local",
                        "deviceID": f"hc-local-{self.haid[-6:]}",
                    }
                ],
            }
            self._send_raw(reply)
            threading.Thread(target=self._post_init_sequence, daemon=True).start()
            return

        if action == "RESPONSE" and msg_id is not None:
            with self._pending_lock:
                entry = self._pending_responses.get(msg_id)
                if entry is not None:
                    evt, holder = entry
                    holder["msg"] = msg
                    evt.set()

        if "code" in msg:
            return

        if resource == "/ci/services" and action == "RESPONSE":
            for svc in msg.get("data") or []:
                self._services[svc["service"]] = int(svc["version"])
            return

        if resource in ("/iz/info", "/ci/info") and msg.get("data"):
            self.device_info.update(msg["data"][0])
            return

        if resource in ("/ro/allDescriptionChanges", "/ro/descriptionChange") and msg.get("data"):
            self._apply_description_changes(msg["data"])
            return

        if resource in ("/ro/allMandatoryValues", "/ro/values") and msg.get("data"):
            self._apply_values(msg["data"])
            return

    def _apply_description_changes(self, items: List[Dict[str, Any]]) -> None:
        changed: Dict[str, Any] = {}
        with self._features_lock:
            for item in items:
                uid_str = str(item.get("uid"))
                feat = self.features.get(uid_str)
                if feat is None:
                    feat = {"uid": int(uid_str), "name": f"UID_{uid_str}", "kind": "status"}
                    self.features[uid_str] = feat
                for key in ("access", "available", "min", "max", "default"):
                    if key in item:
                        val = item[key]
                        feat[key] = val.lower() if key == "access" and isinstance(val, str) else val
                if "value" in item:
                    self._apply_single_value(uid_str, item["value"], changed)
        if changed and self._on_state_change:
            self._on_state_change(self.appliance_id, changed)

    def _apply_values(self, items: List[Dict[str, Any]]) -> None:
        changed: Dict[str, Any] = {}
        with self._features_lock, self._state_lock:
            for item in items:
                uid_str = str(item.get("uid"))
                if "value" in item:
                    self._apply_single_value(uid_str, item["value"], changed)
        if changed and self._on_state_change:
            self._on_state_change(self.appliance_id, changed)

    def _apply_single_value(self, uid_str: str, raw_val: Any, changed: Dict[str, Any]) -> None:
        feat = self.features.get(uid_str)
        name = feat.get("name") if feat else f"UID_{uid_str}"
        if not name:
            name = f"UID_{uid_str}"

        resolved: Any = raw_val
        if feat:
            if feat.get("kind") in ("active_program", "selected_program") or name == "BSH.Common.Option.BaseProgram":
                prog_feat = self.features.get(str(raw_val))
                if prog_feat and prog_feat.get("name"):
                    resolved = prog_feat["name"].split(".")[-1]
                elif str(raw_val) == "0" or raw_val is None:
                    resolved = "None"
                else:
                    resolved = str(raw_val)
            elif isinstance(feat.get("values"), dict):
                resolved = feat["values"].get(str(raw_val), str(raw_val))
            elif feat.get("protocol_type") == "Boolean" and raw_val is not None:
                resolved = str(raw_val).lower() in ("1", "true", "on") if isinstance(raw_val, str) else bool(raw_val)

        with self._state_lock:
            prev = self.state.get(name)
            self.raw_state[name] = raw_val
            self.state[name] = resolved
            if prev != resolved:
                changed[name] = resolved

    def _resolve_feature(self, feature_or_uid: str | int) -> tuple[str, Dict[str, Any]]:
        with self._features_lock:
            if isinstance(feature_or_uid, int) or str(feature_or_uid).isdigit():
                uid_str = str(feature_or_uid)
                if uid_str in self.features:
                    return uid_str, self.features[uid_str]
            uid_str = self._by_name.get(str(feature_or_uid), "")
            if uid_str and uid_str in self.features:
                return uid_str, self.features[uid_str]
        raise HomeConnectError(f"Unknown feature: {feature_or_uid}", status_code=404, code="feature_not_found")

    def _resolve_program_uid(self, program: str | int) -> int:
        if isinstance(program, int) or str(program).isdigit():
            uid = int(program)
            if str(uid) in self.features:
                return uid
        target = str(program).strip().lower()
        with self._features_lock:
            for uid_str, feat in self.features.items():
                if feat.get("kind") != "program":
                    continue
                fname = feat.get("name", "")
                leaf = fname.split(".")[-1].lower()
                if fname.lower() == target or leaf == target:
                    return int(uid_str)
        raise HomeConnectError(f"Unknown program: {program}", status_code=404, code="program_not_found")

    def write_value(self, feature: str | int, value: Any) -> Any:
        """Write a feature value via POST /ro/values with FK-5 541 retry."""
        uid_str, feat = self._resolve_feature(feature)
        kind = feat.get("kind")
        if kind == "selected_program":
            return self.select_program(value)
        if kind == "active_program":
            if str(value).strip().lower() in ("off", "stop", "none", "0", "false", ""):
                return self.stop_program()
            return self.start_program(value)

        wire_val = value
        if kind == "command" and value in (True, "true", "True", 1, "1", None):
            wire_val = True
        elif isinstance(feat.get("values"), dict):
            if isinstance(value, str) and not value.isdigit():
                match = next((int(k) for k, v in feat["values"].items() if v.lower() == value.lower()), None)
                if match is None:
                    raise HomeConnectError(f"Invalid enum value '{value}' for {feat['name']}", code="invalid_value")
                wire_val = match
            else:
                wire_val = int(value)
        elif feat.get("protocol_type") == "Boolean":
            if isinstance(value, str):
                wire_val = value.strip().lower() in ("1", "true", "on", "yes")
            else:
                wire_val = bool(value)
        elif feat.get("protocol_type") == "Integer":
            wire_val = int(round(float(value)))
            if feat.get("min") is not None:
                wire_val = max(int(feat["min"]), wire_val)
            if feat.get("max") is not None:
                wire_val = min(int(feat["max"]), wire_val)
        elif feat.get("protocol_type") == "Float":
            wire_val = float(value)
            if wire_val.is_integer():
                wire_val = int(wire_val)

        # FK-5: Retry up to 3 times on 541 ProcessStateNotCompliant
        last_exc: Optional[Exception] = None
        for attempt in range(4):
            access = str(feat.get("access") or "read").lower()
            if access not in ("readwrite", "writeonly"):
                if attempt < 3:
                    time.sleep(1.0)
                    continue
                raise HomeConnectError(
                    f"Feature {feat['name']} is not writable (access={access})",
                    status_code=403,
                    code="not_writable",
                )
            try:
                self._request("/ro/values", action="POST", data=[{"uid": int(uid_str), "value": wire_val}])
                return wire_val
            except HomeConnectError as exc:
                last_exc = exc
                if exc.code == "hc_541" and attempt < 3:
                    time.sleep(1.0)
                    continue
                raise
        if last_exc:
            raise last_exc
        return wire_val

    def select_program(self, program: str | int, options: Optional[List[Dict[str, Any]]] = None) -> None:
        uid = self._resolve_program_uid(program)
        data: Dict[str, Any] = {"program": uid}
        if options:
            data["options"] = options
        self._request("/ro/selectedProgram", action="POST", data=[data])

    def start_program(
        self,
        program: Optional[str | int] = None,
        options: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        # Safety check: Hobs / Cooktops do not allow remote starting of heating zones
        if self.appliance_type.lower() in ("hob", "cooktop"):
            raise HomeConnectError(
                "Remote start of heating zones is disabled on induction hobs for safety reasons.",
                status_code=403,
                code="hob_remote_start_blocked",
            )
        if program is None:
            prog = self.state.get("BSH.Common.Root.SelectedProgram")
            if not prog or prog == "None":
                raise HomeConnectError("No program selected to start", code="no_program_selected")
            program = prog
        uid = self._resolve_program_uid(program)
        if "BSH.Common.Command.StartProgram" in self._by_name:
            cmd_uid = int(self._by_name["BSH.Common.Command.StartProgram"])
            self._request("/ro/values", action="POST", data=[{"uid": cmd_uid, "value": True}])
            return
        data: Dict[str, Any] = {"program": uid}
        if options:
            data["options"] = options
        self._request("/ro/activeProgram", action="POST", data=[data])

    def stop_program(self) -> None:
        if "BSH.Common.Command.AbortProgram" in self._by_name:
            cmd_uid = int(self._by_name["BSH.Common.Command.AbortProgram"])
            try:
                self._request("/ro/values", action="POST", data=[{"uid": cmd_uid, "value": True}])
                return
            except HomeConnectError:
                pass
        self._request("/ro/activeProgram", action="DELETE")

    def pause_program(self) -> None:
        self.write_value("BSH.Common.Command.PauseProgram", True)

    def resume_program(self) -> None:
        self.write_value("BSH.Common.Command.ResumeProgram", True)

    def refresh_values(self) -> None:
        if not self.connected:
            raise HomeConnectError("Appliance is offline", status_code=503, code="device_offline")
        self._request("/ro/allMandatoryValues", action="GET")
        self._request("/ro/allDescriptionChanges", action="GET")

    def snapshot_state(self) -> Dict[str, Any]:
        with self._state_lock:
            return dict(self.state)
