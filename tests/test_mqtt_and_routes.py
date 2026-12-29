"""Unit tests for Home Assistant discovery curation, hob safety, and FastAPI routes."""

from fastapi.testclient import TestClient

from homeconnect_local.api import HomeConnectLocalAPI
from homeconnect_local.mqtt_bridge import MQTTBridge
from homeconnect_local.routes import create_app, register_routes


def test_hob_discovery_blocks_remote_start_buttons_and_exposes_main_zones():
    bridge = MQTTBridge(on_command=lambda *_: None)
    hob = {
        "haid": "112233445566778899",
        "slug": "siemens_hob_ex877lyv1e",
        "name": "Siemens Hob EX877LYV1E",
        "brand": "SIEMENS",
        "type": "Hob",
        "model": "EX877LYV1E/01",
        "features": {
            "256": {"uid": 256, "name": "BSH.Common.Root.ActiveProgram", "kind": "active_program", "access": "read"},
            "257": {"uid": 257, "name": "BSH.Common.Root.SelectedProgram", "kind": "selected_program", "access": "read"},
            "552": {"uid": 552, "name": "BSH.Common.Status.OperationState", "kind": "status", "access": "read", "values": {"0": "Inactive", "3": "Run"}},
            "4100": {"uid": 4100, "name": "Cooking.Hob.Status.Zone.100.PowerLevel", "kind": "status", "access": "read", "values": {"0": "Off", "18": "9"}},
            "4101": {"uid": 4101, "name": "Cooking.Hob.Status.Zone.121.PowerLevel", "kind": "status", "access": "read", "values": {"0": "Off"}},
        },
    }
    doc = bridge.build_discovery_bundle(hob)
    comps = doc["components"]
    assert "start_program" not in comps
    assert "stop_program" not in comps
    assert "cooking_hob_status_zone_100_powerlevel" in comps
    # Extension zone 121 is not in curated mode
    assert "cooking_hob_status_zone_121_powerlevel" not in comps


def test_oven_discovery_includes_cavity_and_flat_features_and_controls():
    bridge = MQTTBridge(on_command=lambda *_: None)
    oven = {
        "haid": "998877665544332211",
        "slug": "siemens_oven_hb876gds6s",
        "name": "Siemens Oven HB876GDS6S",
        "brand": "SIEMENS",
        "type": "Oven",
        "model": "HB876GDS6S",
        "features": {
            "256": {"uid": 256, "name": "BSH.Common.Root.ActiveProgram", "kind": "active_program", "access": "readwrite"},
            "257": {"uid": 257, "name": "BSH.Common.Root.SelectedProgram", "kind": "selected_program", "access": "readwrite", "values": {"8217": "3DHotAir"}},
            "4096": {"uid": 4096, "name": "Cooking.Oven.Status.CurrentCavityTemperature", "kind": "status", "access": "read", "protocol_type": "Float", "content_type": "temperatureCelsius"},
            "5120": {"uid": 5120, "name": "Cooking.Oven.Option.SetpointTemperature", "kind": "option", "access": "readwrite", "protocol_type": "Float", "content_type": "temperatureCelsius", "min": 30, "max": 300},
            "4362": {"uid": 4362, "name": "Cooking.Oven.Setting.OvenLightDuringOperation", "kind": "setting", "access": "readwrite", "protocol_type": "Boolean"},
        },
    }
    doc = bridge.build_discovery_bundle(oven)
    comps = doc["components"]
    assert "start_program" in comps
    assert "stop_program" in comps
    assert "cooking_oven_status_currentcavitytemperature" in comps
    assert "cooking_oven_option_setpointtemperature" in comps
    assert comps["cooking_oven_setting_ovenlightduringoperation"]["platform"] == "switch"


def test_fastapi_routes_and_hob_start_safety(tmp_path):
    db_file = tmp_path / "test.db"
    api_obj = HomeConnectLocalAPI(str(db_file))
    api_obj.mqtt.enabled = False
    app = create_app()
    register_routes(app, lambda: api_obj)
    client = TestClient(app)

    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"

    r2 = client.post(
        "/setup/pair",
        json={
            "host": "10.0.0.99",
            "haid": "010203040506070809",
            "name": "Siemens Hob",
            "appliance_type": "Hob",
            "connection_type": "AES",
            "psk64": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
            "iv64": "BBBBBBBBBBBBBBBBBBBBBB",
        },
    )
    assert r2.status_code == 200
    dev_id = r2.json()["device"]["device_id"]

    # Trying to start a Hob must be blocked with 403
    r3 = client.post(f"/devices/{dev_id}/start")
    assert r3.status_code == 403
    assert r3.json()["code"] == "hob_remote_start_blocked"
    api_obj.db.close()


def test_builtin_profile_downloader_helpers_and_backup_endpoints(tmp_path):
    import io
    import json
    from zipfile import ZipFile

    from homeconnect_local.cloud import _extract_code_and_state, _save_bruestel_zip, get_profiles_dir, start_cloud_oauth

    # 1. Region + scope support from bruestel/homeconnect-profile-downloader
    started = start_cloud_oauth(region="NA", target="homeconnectdirect")
    assert started["region"] == "NA"
    assert started["authorize_url"].startswith("https://api-rna.home-connect.com/security/oauth/authorize?")
    assert "ReadOrigApi" in started["authorize_url"]

    # 2. Extract code/state directly from pasted browser console error message
    console_msg = "Failed to launch 'hcauth://auth/prod?code=my%20code&state=" + started["state"] + "' because the scheme does not have a registered handler."
    code, st = _extract_code_and_state(console_msg, started["state"])
    assert code == "my code"
    assert st == started["state"]

    # 3. Saved profile ZIP listing, download, re-import, and deletion via REST API
    db_file = tmp_path / "test_profiles.db"
    api_obj = HomeConnectLocalAPI(str(db_file))
    api_obj.mqtt.enabled = False
    pdir = get_profiles_dir(str(db_file))

    iddf_buf = io.BytesIO()
    with ZipFile(iddf_buf, "w") as zf:
        zf.writestr("010203040506070809_FeatureMapping.xml", '<featureMapping><featureList><feature refUID="0200">BSH.Common.Status.OperationState</feature></featureList></featureMapping>')
        zf.writestr("010203040506070809_DeviceDescription.xml", '<device><description><brand>SIEMENS</brand><type>Oven</type><vib>HB876GDS6S</vib></description><statusList><status uid="0200" refCID="03" refDID="80" access="read"/></statusList></device>')

    zip_name = _save_bruestel_zip(
        pdir,
        "homeconnect_local_hass",
        {
            "haId": "010203040506070809",
            "type": "Oven",
            "brand": "SIEMENS",
            "vib": "HB876GDS6S",
            "mac": "68-A4-0E-01-80-29",
            "connectionType": "AES",
            "key": "A" * 43,
            "iv": "B" * 22,
        },
        iddf_buf.getvalue(),
        "2026-12-29_10-00-00",
    )

    app = create_app()
    register_routes(app, lambda: api_obj)
    client = TestClient(app)

    r_start = client.post("/setup/cloud/start", json={"region": "EU", "target": "homeconnect_local_hass"})
    assert r_start.status_code == 200
    assert r_start.json()["region"] == "EU"

    r_list = client.get("/setup/profiles")
    assert r_list.status_code == 200
    assert any(f["filename"] == zip_name for f in r_list.json()["files"])

    r_dl = client.get(f"/setup/profiles/{zip_name}")
    assert r_dl.status_code == 200
    with ZipFile(io.BytesIO(r_dl.content), "r") as zf:
        meta = json.loads(zf.read("010203040506070809.json"))
        assert meta["haId"] == "010203040506070809"

    r_imp = client.post(f"/setup/profiles/{zip_name}/import")
    assert r_imp.status_code == 200
    assert r_imp.json()["imported"] == 1

    r_bad = client.get("/setup/profiles/evil.txt")
    assert r_bad.status_code == 400

    r_del = client.delete(f"/setup/profiles/{zip_name}")
    assert r_del.status_code == 200
    assert client.get("/setup/profiles").json()["files"] == []
    api_obj.db.close()


def test_cdp_redirect_extraction_and_url_redaction():
    from homeconnect_local.browser_login import _public_url_label, extract_oauth_redirect_from_cdp

    assert _public_url_label("https://api.home-connect.com/security/oauth/redirect_target?code=secret&state=st") == "https://api.home-connect.com/security/oauth/redirect_target"

    evt_hcauth = {
        "method": "Network.requestWillBeSent",
        "params": {
            "request": {"url": "hcauth://auth/prod?code=abc123&state=xyz"},
        },
    }
    assert extract_oauth_redirect_from_cdp(evt_hcauth) == "hcauth://auth/prod?code=abc123&state=xyz"

    evt_redir = {
        "method": "Network.responseReceivedExtraInfo",
        "params": {
            "headers": {"Location": "hcauth://auth/prod?code=def456&state=uvw"},
        },
    }
    assert extract_oauth_redirect_from_cdp(evt_redir) == "hcauth://auth/prod?code=def456&state=uvw"

    evt_target = {
        "method": "Network.requestWillBeSent",
        "params": {
            "request": {"url": "https://api.home-connect.com/security/oauth/redirect_target?code=g1&state=s1"},
        },
    }
    # Intermediate SingleKey -> Home Connect redirect_target must NOT stop capture prematurely
    assert extract_oauth_redirect_from_cdp(evt_target) is None
    assert extract_oauth_redirect_from_cdp({"method": "Page.screencastFrame", "params": {}}) is None


def test_oven_program_translations_and_ordering():
    from homeconnect_local.api import _extract_summary_fields
    from homeconnect_local.translations import translate_program_name

    assert translate_program_name("Cooking.Oven.Program.HeatingMode.HotAir") == "Hot Air (4D / Fan)"
    assert translate_program_name("Cooking.Oven.Program.Dish.Automatic.Konv.Gulasch") == "Goulash (Auto)"
    assert translate_program_name("Cooking.Oven.Program.Dish.Meatprobe.Konv.Entenbrust") == "Duck Breast (Meatprobe)"

    summary = _extract_summary_fields(
        {"BSH.Common.Root.SelectedProgram": "Entenbrust"},
        {
            "12710": {"name": "Cooking.Oven.Program.Dish.Recommendation.Konv.Entenbrust", "kind": "program", "available": True},
            "8201": {"name": "Cooking.Oven.Program.HeatingMode.HotAir", "kind": "program", "available": True},
        },
    )
    progs = summary["Programs"]
    assert progs[0]["label"] == "Hot Air (4D / Fan)"
    assert progs[0]["group"] == "Heating Modes"
    assert progs[1]["label"] == "Duck Breast (Preset)"


def test_diagnostics_export_redacts_secrets_and_hob_settings_discovery(tmp_path):
    db_file = tmp_path / "diag.db"
    api_obj = HomeConnectLocalAPI(str(db_file))
    api_obj.mqtt.enabled = False
    app = create_app()
    register_routes(app, lambda: api_obj)
    client = TestClient(app)

    r_pair = client.post(
        "/setup/pair",
        json={
            "host": "10.0.0.191",
            "haid": "SIEMENS-EX877LYV1E-68A40E13AA6B",
            "name": "Siemens Hob",
            "appliance_type": "Hob",
            "connection_type": "AES",
            "psk64": "SecretPskValue1234567890123456789012345678",
            "iv64": "SecretIvValue1234567890",
        },
    )
    assert r_pair.status_code == 200
    did = r_pair.json()["device"]["device_id"]

    r_diag = client.get(f"/devices/{did}/diagnostics")
    assert r_diag.status_code == 200
    body_text = r_diag.text
    assert "SecretPskValue" not in body_text
    assert "SecretIvValue" not in body_text
    assert "10.0.0.191" not in body_text
    assert r_diag.json()["device"]["host"] == "<REDACTED>"

    # Also confirm newly added curated Hob safe settings & timer map to MQTT Discovery
    bridge = MQTTBridge(on_command=lambda *_: None)
    doc = bridge.build_discovery_bundle(
        {
            "haid": "112233",
            "slug": "siemens_hob",
            "name": "Siemens Hob",
            "type": "Hob",
            "features": {
                "1": {"uid": 1, "name": "BSH.Common.Setting.AlarmClock", "kind": "setting", "access": "readwrite", "protocol_type": "Integer"},
                "2": {"uid": 2, "name": "Cooking.Hob.Setting.BridgeZoneMode", "kind": "setting", "access": "readwrite", "protocol_type": "Integer", "values": {"0": "SplitMode", "1": "JoinMode"}},
            },
        }
    )
    assert doc["components"]["bsh_common_setting_alarmclock"]["platform"] == "number"
    assert doc["components"]["cooking_hob_setting_bridgezonemode"]["platform"] == "select"
    api_obj.db.close()
