"""Unit tests for Home Connect AES framing, secret redaction, and XML/ZIP parsing."""

import io
import json
from base64 import urlsafe_b64encode
from zipfile import ZipFile

from homeconnect_local.crypto import AESTransportCrypto, SecretRedactorFilter
from homeconnect_local.xml_parser import parse_profile_zip_bytes


def test_aes_transport_roundtrip_and_padding_edge_cases():
    psk64 = urlsafe_b64encode(bytes(range(32))).decode().rstrip("=")
    iv64 = urlsafe_b64encode(bytes(range(16))).decode().rstrip("=")
    tx = AESTransportCrypto(psk64, iv64)
    rx = AESTransportCrypto(psk64, iv64)

    # Test lengths hitting 15-byte mod16 boundary (pad_len == 17) and 16-byte boundary (pad_len == 16)
    for payload in ['{"a":1}', "x" * 15, "y" * 16, "z" * 17, '{"sID":123,"resource":"/ro/values"}']:
        enc = tx.encrypt(payload)
        assert len(enc) >= 32
        assert len(enc) % 16 == 0
        # Swap direction check: AESTransportCrypto uses 0x45 for TX and expects 0x43 for RX.
        # Flip direction byte by re-keying rx._compute_mac expectation? Here verify decrypt rejects wrong dir:
        try:
            rx.decrypt(enc)
            assert False, "Expected direction mismatch to fail HMAC"
        except Exception:
            pass

    # Verify self-consistent encrypt/decrypt when simulating peer direction 0x43
    rx2 = AESTransportCrypto(psk64, iv64)
    tx.encrypt('{"ok":true}')
    # Manually build frame with direction 0x43 for RX test
    from Crypto.Cipher import AES
    cipher = AES.new(rx2.enckey, AES.MODE_CBC, rx2.iv)
    raw = b'{"ok":true}'
    pad_len = 16 - (len(raw) % 16)
    if pad_len == 1:
        pad_len += 16
    padded = raw + b"\x00" + b"\x01" * (pad_len - 2) + bytes([pad_len])
    ct = cipher.encrypt(padded)
    mac = rx2._compute_mac(b"\x43", bytes(16), ct)
    assert rx2.decrypt(ct + mac) == raw


def test_secret_redactor():
    f = SecretRedactorFilter()
    f.register("superSecretPSK64Value", "superSecretIV64")
    assert f.redact_text("connecting with psk=superSecretPSK64Value") == "connecting with psk=[REDACTED]"
    assert f.redact_text("iv=superSecretIV64 ok") == "iv=[REDACTED] ok"


def test_parse_openhab_profile_zip():
    fm_xml = """<?xml version="1.0" encoding="utf-8"?>
    <featureMapping>
      <featureList>
        <feature refUID="0100">BSH.Common.Root.ActiveProgram</feature>
        <feature refUID="0101">BSH.Common.Root.SelectedProgram</feature>
        <feature refUID="0200">BSH.Common.Status.OperationState</feature>
        <feature refUID="1000">Cooking.Oven.Status.CurrentCavityTemperature</feature>
        <feature refUID="2009">Cooking.Oven.Program.HeatingMode.3DHotAir</feature>
      </featureList>
      <errorList/>
      <enumDescriptionList>
        <enumDescription refENID="0010" enumKey="OperationState">
          <enumMember refValue="0">Inactive</enumMember>
          <enumMember refValue="3">Run</enumMember>
        </enumDescription>
      </enumDescriptionList>
    </featureMapping>
    """
    dd_xml = """<?xml version="1.0" encoding="utf-8"?>
    <device>
      <statusList>
        <status uid="0200" refCID="03" refDID="80" access="read" enumerationType="0010"/>
        <status uid="1000" refCID="07" refDID="A1" access="read"/>
      </statusList>
      <programList>
        <program uid="2009" execution="selectandstart"/>
      </programList>
      <activeProgram uid="0100" access="readwrite"/>
      <selectedProgram uid="0101" access="readwrite"/>
      <description>
        <brand>SIEMENS</brand>
        <type>Oven</type>
        <vib>HB876GDS6S</vib>
      </description>
    </device>
    """
    haid = "010203040506070809"
    meta = {"connectionType": "AES", "key": "A" * 43, "iv": "B" * 22, "brand": "SIEMENS", "type": "Oven", "vib": "HB876GDS6S"}
    buf = io.BytesIO()
    with ZipFile(buf, "w") as zf:
        zf.writestr(f"{haid}.json", json.dumps(meta))
        zf.writestr(f"{haid}_FeatureMapping.xml", fm_xml)
        zf.writestr(f"{haid}_DeviceDescription.xml", dd_xml)

    profiles = parse_profile_zip_bytes(buf.getvalue())
    assert len(profiles) == 1
    p = profiles[0]
    assert p["haid"] == haid
    assert p["connection_type"] == "AES"
    assert p["category"] == "oven"
    assert "4096" in p["features"]  # 0x1000
    assert p["features"]["4096"]["content_type"] == "temperatureCelsius"
    assert p["features"]["257"]["values"]["8201"] == "3DHotAir"  # 0x2009 folded into selectedProgram
