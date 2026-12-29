"""Home Connect local LAN cryptography: AES-256-CBC/HMAC and TLS 1.2 PSK."""

from __future__ import annotations

import hmac
import ipaddress
import logging
import ssl
import threading
from base64 import urlsafe_b64decode
from typing import Optional

from Crypto.Cipher import AES
from Crypto.Hash import HMAC, SHA256
from Crypto.Random import get_random_bytes


class HomeConnectError(Exception):
    """Structured error returned cleanly by API endpoints and workers."""

    def __init__(self, message: str, *, status_code: int = 400, code: str = "homeconnect_error") -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code

    def asdict(self) -> dict:
        return {"error": self.message, "code": self.code}


def decode_b64url(value: str) -> bytes:
    """Decode URL-safe (or standard) Base64 with optional missing padding."""
    cleaned = (value or "").strip().replace("-", "+").replace("_", "/")
    if not cleaned:
        raise HomeConnectError("Missing Base64 key material", code="invalid_key")
    pad = (-len(cleaned)) % 4
    try:
        return urlsafe_b64decode(cleaned.replace("+", "-").replace("/", "_") + ("=" * pad))
    except Exception as exc:
        raise HomeConnectError(f"Invalid Base64 key material: {exc}", code="invalid_key") from exc


def is_ip_address(host: str) -> bool:
    try:
        ipaddress.ip_address((host or "").strip("[]"))
        return True
    except ValueError:
        return False


def _hmac_sha256(key: bytes, msg: bytes) -> bytes:
    return HMAC.new(key, msg=msg, digestmod=SHA256).digest()


class AESTransportCrypto:
    """Stateful AES-256-CBC + chained HMAC-SHA256 framing for ws://<host>:80/homeconnect."""

    def __init__(self, psk64: str, iv64: str) -> None:
        self.psk = decode_b64url(psk64)
        self.iv = decode_b64url(iv64)
        if len(self.psk) != 32:
            raise HomeConnectError(f"Expected 32-byte PSK, got {len(self.psk)} bytes", code="invalid_key")
        if len(self.iv) != 16:
            raise HomeConnectError(f"Expected 16-byte IV, got {len(self.iv)} bytes", code="invalid_key")

        self.enckey = _hmac_sha256(self.psk, b"ENC")
        self.mackey = _hmac_sha256(self.psk, b"MAC")
        self._tx_lock = threading.Lock()
        self._rx_lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        """Reset chained CBC and HMAC state for a fresh WebSocket connection."""
        with self._tx_lock, self._rx_lock:
            self._last_rx_hmac = bytes(16)
            self._last_tx_hmac = bytes(16)
            self._aes_encrypt = AES.new(self.enckey, AES.MODE_CBC, self.iv)
            self._aes_decrypt = AES.new(self.enckey, AES.MODE_CBC, self.iv)

    def _compute_mac(self, direction_byte: bytes, prev_mac: bytes, enc_msg: bytes) -> bytes:
        payload = self.iv + direction_byte + prev_mac + enc_msg
        return _hmac_sha256(self.mackey, payload)[:16]

    def encrypt(self, clear_text: str) -> bytes:
        """Pad, encrypt, and MAC-authenticate an outbound UTF-8 JSON message."""
        raw = clear_text.encode("utf-8")
        pad_len = 16 - (len(raw) % 16)
        if pad_len == 1:
            pad_len += 16
        padding = b"\x00" + get_random_bytes(pad_len - 2) + bytes([pad_len])
        padded = raw + padding

        with self._tx_lock:
            enc_msg = self._aes_encrypt.encrypt(padded)
            tx_mac = self._compute_mac(b"\x45", self._last_tx_hmac, enc_msg)
            self._last_tx_hmac = tx_mac
            return enc_msg + tx_mac

    def decrypt(self, frame: bytes) -> bytes:
        """Verify chained HMAC in constant time and decrypt an inbound binary frame."""
        if not isinstance(frame, (bytes, bytearray)) or len(frame) < 32 or len(frame) % 16 != 0:
            raise HomeConnectError("Malformed AES frame length", code="crypto_desync")

        enc_msg = bytes(frame[:-16])
        their_mac = bytes(frame[-16:])

        with self._rx_lock:
            expected_mac = self._compute_mac(b"\x43", self._last_rx_hmac, enc_msg)
            if not hmac.compare_digest(their_mac, expected_mac):
                raise HomeConnectError("HMAC verification failed (crypto desync)", code="crypto_desync")
            self._last_rx_hmac = their_mac
            decrypted = self._aes_decrypt.decrypt(enc_msg)

        pad_len = decrypted[-1]
        if pad_len < 2 or pad_len > len(decrypted):
            raise HomeConnectError(f"Invalid padding length {pad_len}", code="crypto_desync")
        return decrypted[:-pad_len]


def create_tls_psk_context(psk64: str) -> ssl.SSLContext:
    """Create a TLS 1.2 PSK client context using Python 3.13+ native OpenSSL PSK support."""
    psk = decode_b64url(psk64)
    if not getattr(ssl, "HAS_PSK", False):
        raise HomeConnectError(
            "TLS-PSK requires Python 3.13+ with OpenSSL PSK support",
            status_code=500,
            code="tls_psk_unsupported",
        )
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    ctx.set_ciphers("PSK")
    ctx.set_psk_client_callback(lambda _hint: ("HCCOM_Local_App", psk))
    return ctx


class SecretRedactorFilter(logging.Filter):
    """Scrubs known runtime secrets (psk64, iv64, passwords) from log records."""

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._secrets: set[str] = set()

    def register(self, *values: Optional[str]) -> None:
        with self._lock:
            for val in values:
                if val and isinstance(val, str) and len(val.strip()) >= 6:
                    self._secrets.add(val.strip())

    def redact_text(self, text: str) -> str:
        with self._lock:
            secrets_snapshot = list(self._secrets)
        out = text
        for sec in secrets_snapshot:
            if sec in out:
                out = out.replace(sec, "[REDACTED]")
        return out

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            redacted = self.redact_text(rendered)
            if redacted != rendered:
                record.msg = redacted
                record.args = ()
        except Exception:
            pass
        return True


SECRET_REDACTOR = SecretRedactorFilter()
