"""LAN auto-discovery for Home Connect appliances (mDNS _homeconnect._tcp + /homeconnect protocol probe)."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import socket
import ssl
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set

logger = logging.getLogger(__name__)

HC_MDNS_TYPE = "_homeconnect._tcp.local."


@dataclass
class DiscoveredHCAppliance:
    ip: str
    port: int
    connection_hint: str
    hostname: Optional[str] = None
    haid: Optional[str] = None
    brand: Optional[str] = None
    app_type: Optional[str] = None
    model: Optional[str] = None
    discovery_method: str = "mdns"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ip": self.ip,
            "port": self.port,
            "connection_hint": self.connection_hint,
            "hostname": self.hostname,
            "haid": self.haid,
            "brand": self.brand,
            "type": self.app_type,
            "model": self.model,
            "discovery_method": self.discovery_method,
        }


def get_primary_ipv4() -> Optional[str]:
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        sock.close()
        return ip
    except Exception:
        return None


async def discover_mdns(timeout: float = 3.0) -> List[DiscoveredHCAppliance]:
    """Browse _homeconnect._tcp.local. on the LAN."""
    try:
        from zeroconf import IPVersion, ServiceStateChange
        from zeroconf.asyncio import AsyncServiceBrowser, AsyncZeroconf
    except Exception as exc:
        logger.debug("mDNS unavailable: %s", exc)
        return []

    azc = AsyncZeroconf(ip_version=IPVersion.V4Only)
    found_names: List[str] = []
    seen: Set[str] = set()

    def _on_change(zeroconf: Any, service_type: str, name: str, state_change: Any) -> None:
        if state_change in (ServiceStateChange.Added, ServiceStateChange.Updated) and name not in seen:
            seen.add(name)
            found_names.append(name)

    browser = None
    results: List[DiscoveredHCAppliance] = []
    try:
        browser = AsyncServiceBrowser(azc.zeroconf, HC_MDNS_TYPE, handlers=[_on_change])
        await asyncio.sleep(timeout)
        for name in found_names:
            info = await azc.async_get_service_info(HC_MDNS_TYPE, name, timeout=1500)
            if not info:
                continue
            addrs = info.parsed_addresses(IPVersion.V4Only)
            if not addrs:
                continue
            txt = {
                (k.decode("utf-8", "replace") if isinstance(k, bytes) else str(k)): (
                    v.decode("utf-8", "replace") if isinstance(v, bytes) else ("" if v is None else str(v))
                )
                for k, v in (info.properties or {}).items()
            }
            port = int(info.port or 80)
            server_host = (info.server or "").rstrip(".")
            short_host = server_host[:-6] if server_host.endswith(".local") else server_host
            parts = short_host.split("-")
            inferred_brand = txt.get("brand") or (parts[0] if len(parts) >= 2 else None)
            inferred_model = txt.get("vib") or txt.get("model") or (parts[1] if len(parts) >= 3 else None)

            results.append(
                DiscoveredHCAppliance(
                    ip=addrs[0],
                    port=port,
                    connection_hint="TLS" if port == 443 else "AES",
                    hostname=info.server,
                    haid=txt.get("id") or txt.get("haId") or short_host or None,
                    brand=inferred_brand,
                    app_type=txt.get("type"),
                    model=inferred_model,
                    discovery_method="mdns",
                )
            )
    finally:
        if browser:
            with contextlib.suppress(Exception):
                await browser.async_cancel()
        with contextlib.suppress(Exception):
            await azc.async_close()
    return results


async def _probe_homeconnect_ws80(ip: str, timeout: float = 0.5) -> bool:
    """Verify if port 80 responds with WebSocket 101 Switching Protocols on /homeconnect."""
    writer = None
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(ip, 80), timeout=timeout)
        req = (
            f"GET /homeconnect HTTP/1.1\r\n"
            f"Host: {ip}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode("ascii")
        writer.write(req)
        await writer.drain()
        resp = await asyncio.wait_for(reader.read(160), timeout=timeout)
        first_line = resp.decode("latin1", errors="replace").splitlines()[0] if resp else ""
        return first_line.startswith("HTTP/1.1 101")
    except Exception:
        return False
    finally:
        if writer:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()


def _is_standard_cert_https(ip: str, timeout: float = 0.6) -> bool:
    """Return True if port 443 completes a normal certificate TLS handshake (not TLS-PSK)."""
    sock = None
    try:
        sock = socket.create_connection((ip, 443), timeout=timeout)
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        wrapped = ctx.wrap_socket(sock, server_hostname=ip)
        wrapped.close()
        return True
    except ssl.SSLError as exc:
        msg = str(exc).lower()
        # TLS-PSK appliances reject non-PSK ClientHello with handshake_failure / alert
        if "handshake" in msg or "alert" in msg or "no shared cipher" in msg:
            return False
        return True
    except Exception:
        return True
    finally:
        if sock:
            with contextlib.suppress(Exception):
                sock.close()


async def _probe_homeconnect_tls443(ip: str, timeout: float = 0.6) -> bool:
    """Check if port 443 is open and rejects non-PSK TLS handshakes (characteristic of TLS-PSK appliances)."""
    writer = None
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(ip, 443), timeout=timeout)
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()
        writer = None
    except Exception:
        return False

    is_std_https = await asyncio.to_thread(_is_standard_cert_https, ip, timeout)
    return not is_std_https


def _resolve_subnet_prefix(subnet_or_ip: str) -> Optional[str]:
    raw = (subnet_or_ip or "").strip()
    if not raw:
        return None
    try:
        if "/" in raw:
            net = ipaddress.ip_network(raw, strict=False)
            if net.version != 4:
                return None
            return ".".join(str(net.network_address).split(".")[:3])
        addr = ipaddress.ip_address(raw)
        if addr.version != 4:
            return None
        return ".".join(str(addr).split(".")[:3])
    except ValueError:
        return None


async def scan_subnet(subnet_or_ip: str, timeout: float = 0.5, concurrency: int = 48) -> List[DiscoveredHCAppliance]:
    """Probe a /24 subnet for genuine Home Connect endpoints (/homeconnect WS on 80, TLS-PSK on 443)."""
    prefix = _resolve_subnet_prefix(subnet_or_ip)
    if not prefix:
        return []

    sem = asyncio.Semaphore(concurrency)

    async def _check(candidate: str) -> Optional[DiscoveredHCAppliance]:
        async with sem:
            if await _probe_homeconnect_ws80(candidate, timeout=timeout):
                return DiscoveredHCAppliance(ip=candidate, port=80, connection_hint="AES", discovery_method="ws_probe")
            if await _probe_homeconnect_tls443(candidate, timeout=timeout):
                return DiscoveredHCAppliance(ip=candidate, port=443, connection_hint="TLS", discovery_method="tls_probe")
            return None

    tasks = [_check(f"{prefix}.{i}") for i in range(1, 255)]
    checked = await asyncio.gather(*tasks, return_exceptions=True)
    return [item for item in checked if isinstance(item, DiscoveredHCAppliance)]
