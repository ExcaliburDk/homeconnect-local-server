"""Server-side embedded Chromium (CDP) session for interactive Home Connect OAuth login.

Streams live viewport frames via Page.startScreencast over a FastAPI WebSocket
to the Web UI and forwards pointer/keyboard inputs while intercepting the
hcauth://auth/prod?code=... redirect natively on the server (zero F12/DevTools
or external apps required).
"""

from __future__ import annotations

import base64
import json
import logging
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Optional
from urllib.parse import urlparse

import websocket

from .crypto import HomeConnectError

logger = logging.getLogger(__name__)

_VIEW_WIDTH = 500
_VIEW_HEIGHT = 680
_SESSION_TTL = 600


def find_chromium_binary() -> Optional[str]:
    """Locate Chromium/Chrome executable installed in container or host."""
    env_bin = os.getenv("CHROMIUM_PATH")
    if env_bin and Path(env_bin).exists():
        return env_bin
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "msedge"):
        found = shutil.which(name)
        if found:
            return found
    for fallback in ("/usr/bin/chromium", "/usr/bin/chromium-browser", "/usr/bin/google-chrome"):
        if Path(fallback).exists():
            return fallback
    return None


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _public_url_label(url: Optional[str]) -> str:
    """Return scheme + host + path only (strips OAuth query params cleanly)."""
    if not url:
        return ""
    try:
        p = urlparse(url)
        if p.scheme and p.netloc:
            return f"{p.scheme}://{p.netloc}{p.path}"
    except Exception:
        pass
    return url.split("?", 1)[0]


def extract_oauth_redirect_from_cdp(message: Dict[str, Any]) -> Optional[str]:
    """Inspect a CDP event dict for the final hcauth://auth/prod?code=... redirect URL.

    Important: SingleKey ID first redirects to api.home-connect.com/security/oauth/redirect_target
    carrying an intermediate SingleKey code/state. We must NOT stop there — we let Chromium
    follow redirect_target so Home Connect issues the real 302 hcauth://auth/prod?code=...&state=...
    """
    method = message.get("method", "")
    params = message.get("params") or {}
    candidates = []

    if method == "Network.requestWillBeSent":
        candidates.append((params.get("request") or {}).get("url"))
        redir = params.get("redirectResponse") or {}
        headers = redir.get("headers") or {}
        candidates.append(headers.get("location") or headers.get("Location"))
    elif method in ("Network.responseReceived", "Network.responseReceivedExtraInfo"):
        resp = params.get("response") or {}
        headers = resp.get("headers") or params.get("headers") or {}
        candidates.append(resp.get("url"))
        candidates.append(headers.get("location") or headers.get("Location"))
    elif method == "Page.frameRequestedNavigation":
        candidates.append(params.get("url"))
    elif method == "Page.frameNavigated":
        candidates.append((params.get("frame") or {}).get("url"))

    for cand in candidates:
        if isinstance(cand, str) and cand.startswith("hcauth://") and "code=" in cand:
            return cand
    return None


class EmbeddedBrowserSession:
    """Manages one headless Chromium instance + CDP WebSocket relay."""

    def __init__(
        self,
        session_id: str,
        authorize_url: str,
        state: str,
        region: str,
        target: str,
        width: int = _VIEW_WIDTH,
        height: int = _VIEW_HEIGHT,
    ) -> None:
        self.session_id = session_id
        self.authorize_url = authorize_url
        self.state = state
        self.region = region
        self.target = target
        self.width = width
        self.height = height
        self.created_at = time.time()

        self._proc: Optional[subprocess.Popen] = None
        self._profile_dir: Optional[str] = None
        self._ws: Optional[websocket.WebSocket] = None
        self._send_lock = threading.Lock()
        self._cmd_id = 0
        self._stop_event = threading.Event()
        self._reader_thread: Optional[threading.Thread] = None

        self.latest_frame_b64: Optional[str] = None
        self.current_page_label: str = "Loading Home Connect Login…"
        self.captured_redirect: Optional[str] = None
        self.last_error: Optional[str] = None
        self._on_event: Optional[Callable[[Dict[str, Any]], None]] = None

    def set_listener(self, cb: Optional[Callable[[Dict[str, Any]], None]]) -> None:
        self._on_event = cb

    def _emit(self, payload: Dict[str, Any]) -> None:
        if self._on_event:
            try:
                self._on_event(payload)
            except Exception:
                pass

    def start(self) -> None:
        binary = find_chromium_binary()
        if not binary:
            raise HomeConnectError(
                "Chromium is not installed inside this container. Rebuild the Docker image to use embedded browser login.",
                status_code=501,
                code="chromium_missing",
            )

        port = _free_port()
        self._profile_dir = tempfile.mkdtemp(prefix="hc-cdp-")
        cmd = [
            binary,
            "--headless=new",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            f"--remote-debugging-port={port}",
            "--remote-allow-origins=*",
            f"--user-data-dir={self._profile_dir}",
            f"--window-size={self.width},{self.height}",
            "--user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "about:blank",
        ]
        self._proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        ws_url = None
        for _ in range(50):
            if self._proc.poll() is not None:
                raise HomeConnectError("Embedded Chromium exited prematurely.", status_code=500, code="chromium_failed")
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=1.5) as resp:
                    targets = json.loads(resp.read().decode("utf-8"))
                page_target = next((t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")), None)
                if page_target:
                    ws_url = page_target["webSocketDebuggerUrl"]
                    break
            except Exception:
                pass
            time.sleep(0.2)

        if not ws_url:
            self.close()
            raise HomeConnectError("Could not connect to embedded Chromium DevTools port.", status_code=500, code="cdp_connect_failed")

        self._ws = websocket.create_connection(ws_url, suppress_origin=True, timeout=10)
        self._reader_thread = threading.Thread(target=self._read_loop, name=f"cdp-{self.session_id}", daemon=True)
        self._reader_thread.start()

        # Enable events & viewport screencast BEFORE navigating to OAuth authorize_url
        self._send_cdp("Page.enable")
        self._send_cdp("Network.enable")
        self._send_cdp(
            "Emulation.setDeviceMetricsOverride",
            {
                "width": self.width,
                "height": self.height,
                "deviceScaleFactor": 1,
                "mobile": False,
            },
        )
        self._send_cdp(
            "Page.startScreencast",
            {
                "format": "jpeg",
                "quality": 82,
                "maxWidth": self.width,
                "maxHeight": self.height,
                "everyNthFrame": 1,
            },
        )
        self._send_cdp("Page.navigate", {"url": self.authorize_url})

    def _send_cdp(self, method: str, params: Optional[Dict[str, Any]] = None) -> None:
        ws = self._ws
        if not ws or self._stop_event.is_set():
            return
        with self._send_lock:
            self._cmd_id += 1
            msg = {"id": self._cmd_id, "method": method, "params": params or {}}
            try:
                ws.send(json.dumps(msg))
            except Exception as exc:
                logger.debug("CDP send error (%s): %s", method, exc)

    def _read_loop(self) -> None:
        ws = self._ws
        if not ws:
            return
        while not self._stop_event.is_set():
            try:
                ws.settimeout(1.0)
                raw = ws.recv()
            except websocket.WebSocketTimeoutException:
                if time.time() - self.created_at > _SESSION_TTL:
                    self.last_error = "Browser login session timed out."
                    self._emit({"type": "error", "message": self.last_error})
                    break
                continue
            except Exception:
                break

            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except Exception:
                continue

            method = msg.get("method")
            params = msg.get("params") or {}

            if method == "Page.screencastFrame":
                frame_data = params.get("data")
                sid = params.get("sessionId")
                if sid is not None:
                    self._send_cdp("Page.screencastFrameAck", {"sessionId": sid})
                if frame_data:
                    self.latest_frame_b64 = frame_data
                    self._emit({"type": "frame", "data": frame_data})
                continue

            if method == "Page.frameNavigated":
                frame = params.get("frame") or {}
                if not frame.get("parentId") and frame.get("url"):
                    self.current_page_label = _public_url_label(frame["url"])
                    self._emit({"type": "url", "url": self.current_page_label})

            oauth_hit = extract_oauth_redirect_from_cdp(msg)
            if oauth_hit and not self.captured_redirect:
                self.captured_redirect = oauth_hit
                self._emit({"type": "hcauth_captured"})

    def send_mouse(
        self,
        event_type: str,
        x: float,
        y: float,
        button: str = "left",
        delta_y: float = 0,
        click_count: int = 1,
        buttons: int = 0,
    ) -> None:
        params: Dict[str, Any] = {
            "type": event_type,
            "x": max(0, min(self.width, float(x))),
            "y": max(0, min(self.height, float(y))),
            "button": button,
            "buttons": int(buttons),
            "clickCount": click_count,
        }
        if event_type == "mouseWheel":
            params["deltaX"] = 0
            params["deltaY"] = float(delta_y)
        self._send_cdp("Input.dispatchMouseEvent", params)

    def send_text(self, text: str) -> None:
        if text:
            self._send_cdp("Input.insertText", {"text": text})

    def send_key(self, key: str, code: str = "", key_code: int = 0) -> None:
        for ev in ("rawKeyDown", "keyUp"):
            self._send_cdp(
                "Input.dispatchKeyEvent",
                {
                    "type": ev,
                    "key": key,
                    "code": code or key,
                    "windowsVirtualKeyCode": key_code,
                    "nativeVirtualKeyCode": key_code,
                },
            )

    def reload(self) -> None:
        self._send_cdp("Page.reload")

    def close(self) -> None:
        self._stop_event.set()
        self._on_event = None
        if self._ws:
            try:
                self._ws.close()
            except Exception:
                pass
            self._ws = None
        if self._proc:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=3)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None
        if self._profile_dir:
            shutil.rmtree(self._profile_dir, ignore_errors=True)
            self._profile_dir = None


class EmbeddedBrowserManager:
    """Tracks the active embedded browser login session safely."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: Dict[str, EmbeddedBrowserSession] = {}

    def start_session(self, authorize_url: str, state: str, region: str, target: str) -> EmbeddedBrowserSession:
        with self._lock:
            # Close any previous login browser session so RAM stays bounded
            for old in list(self._sessions.values()):
                old.close()
            self._sessions.clear()

            sid = base64.urlsafe_b64encode(os.urandom(12)).decode("ascii").rstrip("=")
            sess = EmbeddedBrowserSession(sid, authorize_url, state, region, target)
            sess.start()
            self._sessions[sid] = sess
            return sess

    def get(self, session_id: str) -> Optional[EmbeddedBrowserSession]:
        with self._lock:
            return self._sessions.get(session_id)

    def close_session(self, session_id: str) -> None:
        with self._lock:
            sess = self._sessions.pop(session_id, None)
        if sess:
            sess.close()

    def close_all(self) -> None:
        with self._lock:
            items = list(self._sessions.values())
            self._sessions.clear()
        for sess in items:
            sess.close()
