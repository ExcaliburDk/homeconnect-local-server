"""FastAPI routes for Home Connect Local Server (Material 3 Web UI, REST API, SSE & Prometheus)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from fastapi import FastAPI, File, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .__version__ import __version__
from .browser_login import EmbeddedBrowserManager
from .cloud import (
    complete_cloud_oauth,
    get_profiles_dir,
    list_saved_profiles,
    safe_profile_path,
    start_cloud_oauth,
)
from .crypto import HomeConnectError
from .discovery import discover_mdns, get_primary_ipv4, scan_subnet
from .xml_parser import infer_category, parse_json_payload, parse_profile_zip_bytes

logger = logging.getLogger(__name__)


def create_app() -> FastAPI:
    app = FastAPI(
        title="Home Connect Local",
        description="Local LAN bridge, MQTT Home Assistant Auto-Discovery & Material 3 Web UI for Home Connect appliances",
        version=__version__,
    )
    static_dir = Path(__file__).parent / "static"
    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.exception_handler(HomeConnectError)
    async def hc_error_handler(_request: Request, exc: HomeConnectError):
        return JSONResponse(status_code=exc.status_code, content=exc.asdict())

    return app


class PairManualRequest(BaseModel):
    host: str = Field(min_length=1, max_length=255)
    haid: str = Field(min_length=6, max_length=64)
    name: Optional[str] = Field(default=None, max_length=120)
    appliance_type: str = Field(default="Oven", max_length=64)
    brand: str = Field(default="Siemens", max_length=64)
    model: Optional[str] = Field(default=None, max_length=64)
    connection_type: str = Field(default="AES", max_length=8)
    psk64: str = Field(min_length=16, max_length=128)
    iv64: Optional[str] = Field(default="", max_length=128)
    features_json: Optional[str] = None


class DeviceUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, max_length=120)
    host: Optional[str] = Field(default=None, max_length=255)
    connection_type: Optional[str] = Field(default=None, max_length=8)


class WriteFeatureRequest(BaseModel):
    feature: str = Field(min_length=1)
    value: Any


class SelectProgramRequest(BaseModel):
    program: str = Field(min_length=1)


class StartProgramRequest(BaseModel):
    program: Optional[str] = None


class LightRequest(BaseModel):
    on: bool


class HomeNameRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class CloudStartRequest(BaseModel):
    region: str = Field(default="EU", max_length=8)
    target: str = Field(default="homeconnect_local_hass", max_length=40)


class CloudExchangeRequest(BaseModel):
    redirect_url: str = Field(min_length=4)
    state: Optional[str] = None
    region: Optional[str] = None
    target: Optional[str] = None
    hosts: Optional[Dict[str, str]] = None


class MqttSettingsRequest(BaseModel):
    mqtt_enabled: Optional[bool] = None
    mqtt_host: Optional[str] = None
    mqtt_port: Optional[int] = Field(default=None, ge=1, le=65535)
    mqtt_username: Optional[str] = None
    mqtt_password: Optional[str] = None
    mqtt_topic: Optional[str] = None
    hass_prefix: Optional[str] = None
    hass_discovery: Optional[str] = None


def _get_home_name(api_obj) -> str:
    return (
        api_obj.db.get_setting("home_name")
        or os.getenv("HOME_NAME")
        or "Home Connect Local Server"
    )


def register_routes(app: FastAPI, get_api: Callable[[], Any]) -> None:
    browser_manager = EmbeddedBrowserManager()
    @app.get("/", include_in_schema=False)
    async def root():
        index_file = Path(__file__).parent / "static" / "index.html"
        if index_file.exists():
            return FileResponse(index_file, media_type="text/html")
        return {"service": "Home Connect Local", "version": __version__, "docs": "/docs"}

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon():
        svg = Path(__file__).parent / "static" / "favicon.svg"
        if svg.exists():
            return FileResponse(svg, media_type="image/svg+xml")
        raise HTTPException(status_code=404, detail="Favicon not found")

    @app.get("/health", tags=["Info"])
    async def health():
        return {"status": "ok", "version": __version__}

    @app.get("/api", tags=["Info"])
    async def api_info():
        return {
            "service": "Home Connect Local",
            "version": __version__,
            "web_ui": "/",
            "docs": "/docs",
            "endpoints": {
                "status": "/status",
                "devices": "/devices",
                "events": "/events",
                "discover": "/discover",
                "metrics": "/metrics",
                "mqtt_settings": "/settings/mqtt",
            },
        }

    @app.get("/status", tags=["Status"])
    async def get_status():
        api_obj = get_api()
        devices = api_obj.get_all_device_views()
        return {
            "service": "Home Connect Local",
            "version": __version__,
            "home_name": _get_home_name(api_obj),
            "device_count": len(devices),
            "connected_count": sum(1 for d in devices if d.get("connected")),
            "last_update": api_obj.last_update,
            "mqtt": api_obj.mqtt.status(),
        }

    @app.get("/metrics", tags=["Status"])
    async def prometheus_metrics():
        api_obj = get_api()
        devices = api_obj.get_all_device_views()
        mqtt_st = api_obj.mqtt.status()
        lines = [
            "# HELP homeconnect_local_info Server metadata info",
            "# TYPE homeconnect_local_info gauge",
            f'homeconnect_local_info{{version="{__version__}"}} 1',
            "# HELP homeconnect_mqtt_connected Whether MQTT broker is connected",
            "# TYPE homeconnect_mqtt_connected gauge",
            f"homeconnect_mqtt_connected {1 if mqtt_st.get('connected') else 0}",
            "# HELP homeconnect_configured_appliances Number of configured appliances",
            "# TYPE homeconnect_configured_appliances gauge",
            f"homeconnect_configured_appliances {len(devices)}",
        ]
        for dev in devices:
            st = dev.get("state") or {}
            labels = (
                f'haid="{dev["haid"]}",'
                f'name="{dev["name"]}",'
                f'type="{dev["type"]}"'
            )
            lines.append(f"homeconnect_appliance_online{{{labels}}} {1 if dev.get('connected') else 0}")
            if isinstance(st.get("CurrentTemperature"), (int, float)):
                lines.append(f"homeconnect_appliance_current_temperature_celsius{{{labels}}} {st['CurrentTemperature']}")
            if isinstance(st.get("TargetTemperature"), (int, float)):
                lines.append(f"homeconnect_appliance_target_temperature_celsius{{{labels}}} {st['TargetTemperature']}")
            if isinstance(st.get("RemainingSeconds"), (int, float)):
                lines.append(f"homeconnect_appliance_remaining_seconds{{{labels}}} {st['RemainingSeconds']}")
            if isinstance(st.get("ProgressPercent"), (int, float)):
                lines.append(f"homeconnect_appliance_progress_percent{{{labels}}} {st['ProgressPercent']}")
        return PlainTextResponse("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")

    @app.get("/events", tags=["Events"])
    async def sse_events(request: Request):
        api_obj = get_api()
        queue: asyncio.Queue = asyncio.Queue(maxsize=100)
        api_obj.event_listeners.add(queue)

        async def event_stream():
            try:
                yield f"data: {json.dumps({'type': 'connected'})}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        evt = await asyncio.wait_for(queue.get(), timeout=20.0)
                        yield f"data: {json.dumps(evt)}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                api_obj.event_listeners.discard(queue)

        return StreamingResponse(event_stream(), media_type="text/event-stream")

    @app.get("/discover", tags=["Discovery"])
    async def discover_lan(timeout: float = 3.0, scan_subnets: bool = False, subnet: Optional[str] = None):
        appliances = await discover_mdns(timeout=min(max(timeout, 1.0), 8.0))
        found = [a.to_dict() for a in appliances]
        if scan_subnets:
            seen_ips = {a["ip"] for a in found}
            api_obj = get_api()
            mqtt_host = (api_obj.get_mqtt_settings() or {}).get("mqtt_host")
            target = subnet or (mqtt_host if mqtt_host and not mqtt_host.startswith("127.") else None) or get_primary_ipv4()
            if target:
                for item in await scan_subnet(target):
                    if item.ip not in seen_ips:
                        found.append(item.to_dict())
                        seen_ips.add(item.ip)
        return {"appliances": found}

    @app.get("/devices", tags=["Devices"])
    async def list_devices():
        api_obj = get_api()
        return {"devices": api_obj.get_all_device_views()}

    @app.get("/devices/{device_id}", tags=["Devices"])
    async def get_device(device_id: int):
        api_obj = get_api()
        view = api_obj.get_device_view(device_id)
        if not view:
            raise HTTPException(status_code=404, detail="Device not found")
        return view

    @app.patch("/devices/{device_id}", tags=["Devices"])
    async def update_device(device_id: int, req: DeviceUpdateRequest):
        api_obj = get_api()
        fields = {k: v for k, v in req.model_dump().items() if v is not None}
        updated = api_obj.update_appliance_settings(device_id, fields)
        if not updated:
            raise HTTPException(status_code=404, detail="Device not found")
        return updated

    @app.delete("/devices/{device_id}", tags=["Devices"])
    async def delete_device(device_id: int):
        api_obj = get_api()
        if not api_obj.delete_appliance(device_id):
            raise HTTPException(status_code=404, detail="Device not found")
        return {"deleted": True}

    @app.get("/devices/{device_id}/diagnostics", tags=["Devices"])
    async def export_device_diagnostics(device_id: int):
        """Export sanitized device diagnostics bundle (keys and host IP redacted)."""
        api_obj = get_api()
        view = api_obj.get_device_view(device_id)
        if not view:
            raise HTTPException(status_code=404, detail="Device not found")
        sess = api_obj.get_session(device_id)
        state = sess.snapshot_state()
        sanitized = {
            "version": __version__,
            "device": {
                "device_id": view.get("device_id"),
                "slug": view.get("slug"),
                "name": view.get("name"),
                "brand": view.get("brand"),
                "type": view.get("type"),
                "model": view.get("model"),
                "vib": view.get("vib"),
                "enumber": view.get("enumber"),
                "connection_type": view.get("connection_type"),
                "host": "<REDACTED>",
                "connected": view.get("connected"),
                "last_error": view.get("last_error"),
                "feature_count": view.get("feature_count"),
            },
            "state_summary": view.get("state"),
            "features": [
                {
                    "uid": int(uid_str),
                    "name": feat.get("name"),
                    "kind": feat.get("kind"),
                    "access": feat.get("access"),
                    "protocol_type": feat.get("protocol_type"),
                    "value": state.get(feat.get("name")),
                    "values": feat.get("values"),
                    "min": feat.get("min"),
                    "max": feat.get("max"),
                }
                for uid_str, feat in sorted(sess.features.items(), key=lambda x: x[1].get("name", ""))
            ],
        }
        fname = f"homeconnect-diag-{view.get('slug') or device_id}.json"
        return JSONResponse(
            content=sanitized,
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    @app.get("/devices/{device_id}/features", tags=["Devices"])
    async def get_device_features(device_id: int):
        api_obj = get_api()
        sess = api_obj.get_session(device_id)
        state = sess.snapshot_state()
        out = []
        for uid_str, feat in sorted(sess.features.items(), key=lambda x: x[1].get("name", "")):
            name = feat.get("name", "")
            out.append(
                {
                    "uid": int(uid_str),
                    "name": name,
                    "kind": feat.get("kind"),
                    "access": feat.get("access"),
                    "available": feat.get("available", True),
                    "protocol_type": feat.get("protocol_type"),
                    "value": state.get(name),
                    "values": feat.get("values"),
                    "min": feat.get("min"),
                    "max": feat.get("max"),
                    "step": feat.get("step"),
                }
            )
        return {"features": out}

    @app.post("/devices/{device_id}/refresh", tags=["Controls"])
    async def refresh_device(device_id: int):
        api_obj = get_api()
        sess = api_obj.get_session(device_id)
        await asyncio.to_thread(sess.refresh_values)
        return {"ok": True}

    @app.post("/refresh", tags=["Controls"])
    async def refresh_all():
        api_obj = get_api()
        for sess in list(api_obj.sessions.values()):
            if sess.connected:
                try:
                    await asyncio.to_thread(sess.refresh_values)
                except Exception:
                    pass
        return {"ok": True}

    @app.post("/devices/{device_id}/select-program", tags=["Controls"])
    async def select_program(device_id: int, req: SelectProgramRequest):
        api_obj = get_api()
        sess = api_obj.get_session(device_id)
        await asyncio.to_thread(sess.select_program, req.program)
        return {"ok": True}

    @app.post("/devices/{device_id}/start", tags=["Controls"])
    async def start_program(device_id: int, req: Optional[StartProgramRequest] = None):
        api_obj = get_api()
        sess = api_obj.get_session(device_id)
        await asyncio.to_thread(sess.start_program, req.program if req else None)
        return {"ok": True}

    @app.post("/devices/{device_id}/stop", tags=["Controls"])
    async def stop_program(device_id: int):
        api_obj = get_api()
        sess = api_obj.get_session(device_id)
        await asyncio.to_thread(sess.stop_program)
        return {"ok": True}

    @app.post("/devices/{device_id}/pause", tags=["Controls"])
    async def pause_program(device_id: int):
        api_obj = get_api()
        sess = api_obj.get_session(device_id)
        await asyncio.to_thread(sess.pause_program)
        return {"ok": True}

    @app.post("/devices/{device_id}/light", tags=["Controls"])
    async def set_light(device_id: int, req: LightRequest):
        api_obj = get_api()
        sess = api_obj.get_session(device_id)
        view = api_obj.get_device_view(device_id) or {}
        light_feat = (view.get("state") or {}).get("LightSettingFeature")
        if not light_feat:
            raise HomeConnectError("No writable light feature detected for this appliance", status_code=404, code="no_light")
        await asyncio.to_thread(sess.write_value, light_feat, req.on)
        return {"ok": True}

    @app.post("/devices/{device_id}/set", tags=["Controls"])
    async def write_feature(device_id: int, req: WriteFeatureRequest):
        api_obj = get_api()
        sess = api_obj.get_session(device_id)
        written = await asyncio.to_thread(sess.write_value, req.feature, req.value)
        return {"ok": True, "feature": req.feature, "value": written}

    @app.get("/devices/{device_id}/history", tags=["Statistics"])
    async def get_history(device_id: int, hours: int = 24, limit: int = 1000):
        api_obj = get_api()
        return {"history": api_obj.db.get_history(device_id, hours=hours, limit=limit)}

    @app.get("/devices/{device_id}/statistics", tags=["Statistics"])
    async def get_device_stats(device_id: int, days: int = 30):
        api_obj = get_api()
        return api_obj.db.get_statistics(device_id, days=days)

    @app.delete("/devices/{device_id}/runs/{run_id}", tags=["Statistics"])
    async def delete_run(device_id: int, run_id: int):
        api_obj = get_api()
        if not api_obj.db.delete_run(device_id, run_id):
            raise HTTPException(status_code=404, detail="Run not found")
        return {"deleted": True}

    @app.get("/statistics", tags=["Statistics"])
    async def get_global_stats(days: int = 30):
        api_obj = get_api()
        return api_obj.db.get_statistics(None, days=days)

    async def _autofill_hosts_via_mdns(profiles: List[Dict[str, Any]], explicit_hosts: Optional[Dict[str, str]] = None) -> None:
        host_map = explicit_hosts or {}
        missing = [p for p in profiles if not p.get("host") and not host_map.get(p["haid"])]
        mdns_list = await discover_mdns(timeout=2.5) if missing else []
        for prof in profiles:
            haid = prof["haid"]
            if haid in host_map and host_map[haid]:
                prof["host"] = host_map[haid].strip()
                continue
            if prof.get("host"):
                continue
            vib = (prof.get("vib") or prof.get("model") or "").lower()
            for disc in mdns_list:
                d_haid = (disc.haid or "").lower()
                if haid.lower() in d_haid or (vib and vib in d_haid):
                    prof["host"] = disc.ip
                    break

    # --- Onboarding / Setup ---
    @app.post("/setup/upload-profile", tags=["Setup"])
    async def upload_profile(
        file: UploadFile = File(...),
        hosts_json: Optional[str] = None,
    ):
        api_obj = get_api()
        content = await file.read()
        fname = (file.filename or "").lower()
        if fname.endswith(".zip"):
            parsed_list = parse_profile_zip_bytes(content)
        else:
            parsed_list = parse_json_payload(content)

        host_map: Dict[str, str] = {}
        if hosts_json:
            try:
                host_map = json.loads(hosts_json)
            except Exception:
                pass

        await _autofill_hosts_via_mdns(parsed_list, host_map)
        added = [api_obj.add_or_update_appliance(prof) for prof in parsed_list]
        return {"imported": len(added), "devices": added}

    @app.post("/setup/cloud/start", tags=["Setup"])
    async def cloud_start(req: Optional[CloudStartRequest] = None):
        return start_cloud_oauth(
            region=req.region if req else "EU",
            target=req.target if req else "homeconnect_local_hass",
        )

    @app.post("/setup/cloud/browser/start", tags=["Setup"])
    async def cloud_browser_start(req: Optional[CloudStartRequest] = None):
        region = req.region if req else "EU"
        target = req.target if req else "homeconnect_local_hass"
        started = start_cloud_oauth(region=region, target=target)
        sess = await asyncio.to_thread(
            browser_manager.start_session,
            started["authorize_url"],
            started["state"],
            started["region"],
            started["target"],
        )
        return {
            "session_id": sess.session_id,
            "region": sess.region,
            "target": sess.target,
            "width": sess.width,
            "height": sess.height,
        }

    @app.post("/setup/cloud/browser/{session_id}/stop", tags=["Setup"])
    async def cloud_browser_stop(session_id: str):
        await asyncio.to_thread(browser_manager.close_session, session_id)
        return {"stopped": True}

    @app.websocket("/setup/cloud/browser/{session_id}/ws")
    async def cloud_browser_ws(websocket: WebSocket, session_id: str):
        sess = browser_manager.get(session_id)
        if not sess:
            await websocket.close(code=4404, reason="Session not found")
            return

        await websocket.accept()
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue(maxsize=30)

        def _enqueue(evt: Dict[str, Any]) -> None:
            if queue.full():
                try:
                    if evt.get("type") == "frame":
                        return
                    queue.get_nowait()
                except Exception:
                    pass
            try:
                queue.put_nowait(evt)
            except Exception:
                pass

        sess.set_listener(lambda evt: loop.call_soon_threadsafe(_enqueue, evt))
        await websocket.send_json({"type": "url", "url": sess.current_page_label})
        if sess.latest_frame_b64:
            await websocket.send_json({"type": "frame", "data": sess.latest_frame_b64})
        if sess.captured_redirect:
            _enqueue({"type": "hcauth_captured"})

        async def _sender() -> None:
            while True:
                evt = await queue.get()
                etype = evt.get("type")
                if etype in ("frame", "url", "error"):
                    await websocket.send_json(evt)
                    if etype == "error":
                        return
                elif etype == "hcauth_captured":
                    await websocket.send_json({"type": "status", "message": "Home Connect authorized! Downloading keys and XML profiles…"})
                    redirect_url = sess.captured_redirect or ""
                    state = sess.state
                    region = sess.region
                    target = sess.target
                    await asyncio.to_thread(browser_manager.close_session, session_id)
                    try:
                        api_obj = get_api()
                        profiles_dir = get_profiles_dir(api_obj.db.db_path)
                        result = await asyncio.to_thread(
                            complete_cloud_oauth,
                            redirect_url,
                            state,
                            region,
                            target,
                            profiles_dir,
                        )
                        profiles = result["profiles"]
                        await _autofill_hosts_via_mdns(profiles)
                        added = [api_obj.add_or_update_appliance(prof) for prof in profiles]
                        await websocket.send_json(
                            {
                                "type": "completed",
                                "imported": len(added),
                                "devices": added,
                                "saved_files": result["saved_files"],
                                "skipped_demo": result["skipped_demo"],
                            }
                        )
                    except Exception as exc:
                        await websocket.send_json({"type": "error", "message": str(exc)})
                    return

        async def _receiver() -> None:
            while True:
                msg = await websocket.receive_json()
                mtype = msg.get("type")
                if mtype == "mouse":
                    sess.send_mouse(
                        msg.get("event", "mouseMoved"),
                        msg.get("x", 0),
                        msg.get("y", 0),
                        msg.get("button", "left"),
                        msg.get("deltaY", 0),
                        msg.get("clickCount", 1),
                        msg.get("buttons", 0),
                    )
                elif mtype == "text":
                    sess.send_text(str(msg.get("text") or ""))
                elif mtype == "key":
                    sess.send_key(
                        str(msg.get("key") or ""),
                        str(msg.get("code") or ""),
                        int(msg.get("keyCode") or 0),
                    )
                elif mtype == "reload":
                    sess.reload()

        sender_task = asyncio.create_task(_sender())
        receiver_task = asyncio.create_task(_receiver())
        try:
            done, pending = await asyncio.wait(
                {sender_task, receiver_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for t in pending:
                t.cancel()
        except WebSocketDisconnect:
            pass
        finally:
            sender_task.cancel()
            receiver_task.cancel()
            await asyncio.to_thread(browser_manager.close_session, session_id)

    @app.post("/setup/cloud/exchange", tags=["Setup"])
    async def cloud_exchange(req: CloudExchangeRequest):
        api_obj = get_api()
        profiles_dir = get_profiles_dir(api_obj.db.db_path)
        result = await asyncio.to_thread(
            complete_cloud_oauth,
            req.redirect_url,
            req.state,
            req.region,
            req.target,
            profiles_dir,
        )
        profiles = result["profiles"]
        await _autofill_hosts_via_mdns(profiles, req.hosts)
        added = [api_obj.add_or_update_appliance(prof) for prof in profiles]
        return {
            "imported": len(added),
            "devices": added,
            "saved_files": result["saved_files"],
            "skipped_demo": result["skipped_demo"],
        }

    @app.get("/setup/profiles", tags=["Setup"])
    async def list_downloaded_profiles():
        api_obj = get_api()
        pdir = get_profiles_dir(api_obj.db.db_path)
        return {"directory": str(pdir), "files": list_saved_profiles(pdir)}

    @app.get("/setup/profiles/{filename}", tags=["Setup"])
    async def download_saved_profile(filename: str):
        api_obj = get_api()
        pdir = get_profiles_dir(api_obj.db.db_path)
        fpath = safe_profile_path(pdir, filename)
        if not fpath.is_file():
            raise HTTPException(status_code=404, detail="Profile file not found")
        media = "application/zip" if fpath.suffix.lower() == ".zip" else "application/json"
        return FileResponse(fpath, media_type=media, filename=fpath.name)

    @app.post("/setup/profiles/{filename}/import", tags=["Setup"])
    async def import_saved_profile(filename: str):
        api_obj = get_api()
        pdir = get_profiles_dir(api_obj.db.db_path)
        fpath = safe_profile_path(pdir, filename)
        if not fpath.is_file():
            raise HTTPException(status_code=404, detail="Profile file not found")
        content = fpath.read_bytes()
        parsed_list = (
            parse_profile_zip_bytes(content)
            if fpath.suffix.lower() == ".zip"
            else parse_json_payload(content)
        )
        await _autofill_hosts_via_mdns(parsed_list)
        added = [api_obj.add_or_update_appliance(prof) for prof in parsed_list]
        return {"imported": len(added), "devices": added}

    @app.delete("/setup/profiles/{filename}", tags=["Setup"])
    async def delete_saved_profile(filename: str):
        api_obj = get_api()
        pdir = get_profiles_dir(api_obj.db.db_path)
        fpath = safe_profile_path(pdir, filename)
        if not fpath.is_file():
            raise HTTPException(status_code=404, detail="Profile file not found")
        fpath.unlink()
        return {"deleted": True}

    @app.post("/setup/pair", tags=["Setup"])
    async def pair_manual(req: PairManualRequest):
        api_obj = get_api()
        features: Dict[str, Any] = {}
        if req.features_json:
            try:
                parsed = parse_json_payload(req.features_json.encode("utf-8"))
                if parsed:
                    features = parsed[0].get("features") or {}
            except Exception:
                features = {}

        model = req.model or req.appliance_type
        data = {
            "haid": req.haid.strip(),
            "host": req.host.strip(),
            "name": (req.name or f"{req.brand} {model}").strip(),
            "brand": req.brand.strip(),
            "type": req.appliance_type.strip(),
            "model": model.strip(),
            "vib": model.strip(),
            "category": infer_category(req.appliance_type),
            "connection_type": req.connection_type.upper(),
            "psk64": req.psk64.strip(),
            "iv64": (req.iv64 or "").strip(),
            "features": features,
        }
        dev = api_obj.add_or_update_appliance(data)
        return {"device": dev}

    # --- Settings ---
    @app.put("/settings/home-name", tags=["Settings"])
    async def set_home_name(req: HomeNameRequest):
        api_obj = get_api()
        api_obj.db.set_setting("home_name", req.name.strip())
        return {"name": req.name.strip()}

    @app.get("/settings/mqtt", tags=["Settings"])
    async def get_mqtt_settings():
        api_obj = get_api()
        cfg = api_obj.get_mqtt_settings()
        cfg["mqtt_password"] = "***" if cfg.get("mqtt_password") else ""
        cfg["status"] = api_obj.mqtt.status()
        return cfg

    @app.put("/settings/mqtt", tags=["Settings"])
    async def put_mqtt_settings(req: MqttSettingsRequest):
        api_obj = get_api()
        payload = {k: v for k, v in req.model_dump().items() if v is not None}
        if payload.get("mqtt_password") == "***":
            payload.pop("mqtt_password")
        updated = api_obj.update_mqtt_settings(payload)
        updated["mqtt_password"] = "***" if updated.get("mqtt_password") else ""
        updated["status"] = api_obj.mqtt.status()
        return updated

    @app.post("/settings/mqtt/republish", tags=["Settings"])
    async def republish_mqtt():
        api_obj = get_api()
        api_obj._publish_all_discovery()
        return {"ok": True, "status": api_obj.mqtt.status()}
