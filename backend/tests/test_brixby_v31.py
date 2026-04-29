"""BRIXBY v3.1 backend API tests.

Covers the major feature expansion from iteration 2:
- MongoDB-backed store
- Two-token auth (admin + mod) with whoami / capability matrix
- Profile capability gating on devices + voice + admin routes
- Profiles GET/POST with admin-only cap enforcement
- HA webhook endpoints (command, scan, event) with X-Brixby-Token auth
- Token rotation (mod token + HA webhook token)
- Voice engines catalog + preview + download + config
- Persistence across restart
- Events log
"""
import os
import time
import pytest
import requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL").rstrip("/")
ADMIN_TOKEN = "brixby-admin-dev-2026"
MOD_TOKEN = "brixby-mod-dev-2026"

ADMIN_ONLY_CAPS = {
    "manage_profiles",
    "configure_integrations",
    "backup_restore",
    "shutdown_services",
}


# -------- fixtures --------

@pytest.fixture
def client():
    s = requests.Session()
    s.headers.update({"Content-Type": "application/json"})
    return s


@pytest.fixture
def admin_client(client):
    client.headers.update({"Authorization": f"Bearer {ADMIN_TOKEN}"})
    return client


@pytest.fixture
def mod_client():
    s = requests.Session()
    s.headers.update(
        {"Content-Type": "application/json", "Authorization": f"Bearer {MOD_TOKEN}"}
    )
    return s


def _webhook_token(admin_client):
    r = admin_client.get(f"{BASE_URL}/api/admin/ha/webhook-info")
    assert r.status_code == 200, r.text
    return r.json()["webhook_token"]


# -------- 1. Storage backend --------

class TestStore:
    def test_status_reports_mongodb_store(self, admin_client):
        r = admin_client.get(f"{BASE_URL}/api/admin/status")
        assert r.status_code == 200
        data = r.json()
        assert "store" in data, f"status missing 'store' key: {data}"
        assert data["store"].get("backend") == "mongodb", data["store"]


# -------- 2. Two-token auth --------

class TestTwoTokenAuth:
    def test_admin_whoami(self, admin_client):
        r = admin_client.get(f"{BASE_URL}/api/admin/whoami")
        assert r.status_code == 200
        data = r.json()
        assert data["profile"] == "admin"
        caps = data["capabilities"]
        assert len(caps) == 14
        assert all(v is True for v in caps.values()), caps

    def test_mod_whoami(self, mod_client):
        r = mod_client.get(f"{BASE_URL}/api/admin/whoami")
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["profile"] == "mod"
        caps = data["capabilities"]
        for cap in ADMIN_ONLY_CAPS:
            assert caps.get(cap) is False, f"mod should NOT have {cap}: {caps}"
        # mod SHOULD have basic device + voice + chat caps
        for cap in ("view_devices", "scan_network", "block_devices", "chat", "use_voice"):
            assert caps.get(cap) is True, f"mod should have {cap}: {caps}"

    def test_invalid_token_rejected(self, client):
        client.headers.update({"Authorization": "Bearer bogus"})
        r = client.get(f"{BASE_URL}/api/admin/whoami")
        assert r.status_code == 401


# -------- 3. Capability gating --------

class TestCapabilityGating:
    def test_mod_can_scan(self, mod_client):
        r = mod_client.get(f"{BASE_URL}/api/devices/scan")
        assert r.status_code == 200, r.text

    def test_mod_can_list_devices(self, mod_client):
        r = mod_client.get(f"{BASE_URL}/api/devices/")
        assert r.status_code == 200, r.text

    def test_mod_blocked_from_profiles(self, mod_client):
        r = mod_client.get(f"{BASE_URL}/api/admin/profiles")
        assert r.status_code == 403, r.text

    def test_mod_blocked_from_ha_config(self, mod_client):
        r = mod_client.post(
            f"{BASE_URL}/api/admin/ha",
            json={"ha_url": "http://x:8123", "ha_token": "t"},
        )
        assert r.status_code == 403, r.text

    def test_mod_blocked_from_backup(self, mod_client):
        r = mod_client.get(f"{BASE_URL}/api/admin/backup")
        assert r.status_code == 403, r.text

    def test_admin_can_access_all(self, admin_client):
        for path, method in [
            ("/api/devices/", "GET"),
            ("/api/admin/profiles", "GET"),
            ("/api/admin/backup", "GET"),
        ]:
            r = admin_client.request(method, f"{BASE_URL}{path}")
            assert r.status_code == 200, f"{path} -> {r.status_code}: {r.text}"


# -------- 4. Profiles endpoint --------

class TestProfiles:
    def test_get_profiles(self, admin_client):
        r = admin_client.get(f"{BASE_URL}/api/admin/profiles")
        assert r.status_code == 200
        data = r.json()
        profiles = data.get("profiles") or data
        # normalize: either {profiles:{admin:..,mod:..,limited:..}} or direct
        if isinstance(profiles, dict) and "admin" in profiles:
            admin_p = profiles["admin"]
            mod_p = profiles["mod"]
            limited_p = profiles["limited"]
        else:
            by_name = {p["profile"]: p for p in profiles}
            admin_p, mod_p, limited_p = by_name["admin"], by_name["mod"], by_name["limited"]
        assert admin_p.get("has_login") is True
        assert mod_p.get("has_login") is True
        assert limited_p.get("has_login") is False
        assert "capabilities" in admin_p and len(admin_p["capabilities"]) == 14

    def test_update_mod_profile_persists(self, admin_client):
        # flip block_devices false on mod
        r = admin_client.post(
            f"{BASE_URL}/api/admin/profiles",
            json={"profile": "mod", "capabilities": {"block_devices": False}},
        )
        assert r.status_code == 200, r.text
        # Verify via GET
        r2 = admin_client.get(f"{BASE_URL}/api/admin/profiles")
        data = r2.json()
        profiles = data.get("profiles") or data
        if isinstance(profiles, dict) and "mod" in profiles:
            mod_p = profiles["mod"]
        else:
            mod_p = next(p for p in profiles if p["profile"] == "mod")
        assert mod_p["capabilities"].get("block_devices") is False
        # Restore
        admin_client.post(
            f"{BASE_URL}/api/admin/profiles",
            json={"profile": "mod", "capabilities": {"block_devices": True}},
        )

    def test_admin_profile_locked(self, admin_client):
        r = admin_client.post(
            f"{BASE_URL}/api/admin/profiles",
            json={"profile": "admin", "capabilities": {"chat": False}},
        )
        assert r.status_code == 400, r.text

    def test_admin_only_cap_forced_false_on_mod(self, admin_client):
        r = admin_client.post(
            f"{BASE_URL}/api/admin/profiles",
            json={"profile": "mod", "capabilities": {"manage_profiles": True}},
        )
        assert r.status_code == 200, r.text
        # re-read
        r2 = admin_client.get(f"{BASE_URL}/api/admin/profiles")
        profiles = r2.json().get("profiles") or r2.json()
        if isinstance(profiles, dict) and "mod" in profiles:
            mod_p = profiles["mod"]
        else:
            mod_p = next(p for p in profiles if p["profile"] == "mod")
        assert mod_p["capabilities"].get("manage_profiles") is False, (
            "server must force admin-only cap to false on mod"
        )


# -------- 5. HA webhook --------

class TestHAWebhook:
    def test_webhook_info_admin_only(self, admin_client, mod_client):
        r = admin_client.get(f"{BASE_URL}/api/admin/ha/webhook-info")
        assert r.status_code == 200
        data = r.json()
        assert "webhook_token" in data
        assert "endpoints" in data
        # mod should NOT access it (configure_integrations)
        r2 = mod_client.get(f"{BASE_URL}/api/admin/ha/webhook-info")
        assert r2.status_code in (401, 403)

    def test_webhook_scan_auth_enforced(self, client, admin_client):
        tok = _webhook_token(admin_client)
        r_bad = client.post(
            f"{BASE_URL}/api/ha/webhook/scan",
            headers={"X-Brixby-Token": "wrong"},
        )
        assert r_bad.status_code == 401
        r_ok = client.post(
            f"{BASE_URL}/api/ha/webhook/scan",
            headers={"X-Brixby-Token": tok},
        )
        assert r_ok.status_code == 200, r_ok.text

    def test_webhook_command(self, client, admin_client):
        tok = _webhook_token(admin_client)
        r = client.post(
            f"{BASE_URL}/api/ha/webhook/command",
            headers={"X-Brixby-Token": tok, "Content-Type": "application/json"},
            json={"prompt": "hello"},
            timeout=30,
        )
        assert r.status_code == 200, r.text
        # body should have some response text (Ollama may be offline; graceful text is ok)
        assert isinstance(r.json(), dict)

    def test_webhook_event_and_events_log(self, client, admin_client):
        tok = _webhook_token(admin_client)
        r = client.post(
            f"{BASE_URL}/api/ha/webhook/event",
            headers={"X-Brixby-Token": tok, "Content-Type": "application/json"},
            json={"event": "motion_detected", "details": {"room": "kitchen"}},
        )
        assert r.status_code == 200, r.text
        time.sleep(0.3)
        r2 = admin_client.get(f"{BASE_URL}/api/admin/events")
        assert r2.status_code == 200
        events = r2.json().get("events", r2.json())
        # search for the ha_motion_detected event in the most recent few
        found = False
        for e in (events if isinstance(events, list) else events.get("items", []))[:20]:
            ev_name = e.get("event") or e.get("type") or ""
            if "motion" in ev_name.lower() or "ha_motion" in ev_name.lower():
                found = True
                break
        assert found, f"motion event not in recent events: {events[:5] if isinstance(events, list) else events}"


# -------- 6. Token rotation --------

class TestTokenRotation:
    def test_rotate_mod_token(self, admin_client):
        r = admin_client.post(f"{BASE_URL}/api/admin/rotate/mod-token")
        assert r.status_code == 200, r.text
        data = r.json()
        new_tok = data.get("mod_token") or data.get("token")
        assert new_tok and new_tok != MOD_TOKEN
        # old mod token rejected
        s = requests.Session()
        s.headers.update({"Authorization": f"Bearer {MOD_TOKEN}"})
        r_old = s.get(f"{BASE_URL}/api/admin/whoami")
        assert r_old.status_code == 401
        # new mod token works
        s2 = requests.Session()
        s2.headers.update({"Authorization": f"Bearer {new_tok}"})
        r_new = s2.get(f"{BASE_URL}/api/admin/whoami")
        assert r_new.status_code == 200
        assert r_new.json()["profile"] == "mod"
        # restore old mod token for subsequent test isolation
        admin_client.post(
            f"{BASE_URL}/api/admin/config", json={"mod_token": MOD_TOKEN}
        )

    def test_rotate_webhook_token(self, admin_client, client):
        old = _webhook_token(admin_client)
        r = admin_client.post(f"{BASE_URL}/api/admin/rotate/webhook-token")
        assert r.status_code == 200, r.text
        data = r.json()
        new = data.get("ha_webhook_token") or data.get("webhook_token") or data.get("token")
        assert new and new != old
        # old rejected
        r_old = client.post(
            f"{BASE_URL}/api/ha/webhook/scan",
            headers={"X-Brixby-Token": old},
        )
        assert r_old.status_code == 401
        # new works
        r_new = client.post(
            f"{BASE_URL}/api/ha/webhook/scan",
            headers={"X-Brixby-Token": new},
        )
        assert r_new.status_code == 200


# -------- 7. Voice engines --------

class TestVoice:
    def test_engines_list(self, admin_client):
        r = admin_client.get(f"{BASE_URL}/api/voice/engines")
        assert r.status_code == 200
        data = r.json()
        engines = data.get("engines", data)
        names = {e.get("id") or e.get("name"): e for e in engines} if isinstance(engines, list) else engines
        for eng in ("pyttsx3", "espeak-ng", "piper"):
            assert eng in names, f"missing engine {eng} in {list(names.keys())}"

    def test_preview_espeak(self, admin_client):
        r = admin_client.post(
            f"{BASE_URL}/api/voice/preview",
            json={"engine": "espeak-ng", "voice_id": "en", "text": "hello"},
            timeout=30,
        )
        assert r.status_code == 200, r.text[:300]
        # WAV: RIFF header
        assert r.content[:4] == b"RIFF", f"not WAV: {r.content[:20]}"

    def test_preview_piper(self, admin_client):
        r = admin_client.post(
            f"{BASE_URL}/api/voice/preview",
            json={"engine": "piper", "voice_id": "en_US-kathleen-low", "text": "hello"},
            timeout=60,
        )
        assert r.status_code == 200, r.text[:300]
        assert r.content[:4] == b"RIFF", f"not WAV: {r.content[:20]}"

    def test_piper_download_already_installed(self, admin_client):
        r = admin_client.post(
            f"{BASE_URL}/api/voice/download",
            json={"voice_id": "en_US-kathleen-low"},
            timeout=60,
        )
        assert r.status_code == 200, r.text
        data = r.json()
        assert data.get("ok") is True
        assert data.get("already_installed") is True

    def test_voice_config_roundtrip(self, admin_client):
        r = admin_client.post(
            f"{BASE_URL}/api/voice/config",
            json={"engine": "piper", "voice_id": "en_US-kathleen-low"},
        )
        assert r.status_code == 200, r.text
        r2 = admin_client.get(f"{BASE_URL}/api/voice/config")
        assert r2.status_code == 200
        cfg = r2.json()
        assert cfg.get("engine") == "piper"
        assert cfg.get("voice_id") == "en_US-kathleen-low"

    def test_mod_can_speak_cannot_config(self, mod_client):
        r_cfg = mod_client.post(
            f"{BASE_URL}/api/voice/config",
            json={"engine": "espeak-ng", "voice_id": "en"},
        )
        assert r_cfg.status_code == 403, r_cfg.text
        r_speak = mod_client.post(
            f"{BASE_URL}/api/voice/speak", json={"text": "hi"}, timeout=30
        )
        # 200 ok / or ok:true / or 503 if TTS completely missing — acceptable envs
        assert r_speak.status_code in (200, 503), r_speak.text[:200]


# -------- 8. Events --------

class TestEvents:
    def test_events_endpoint(self, admin_client):
        r = admin_client.get(f"{BASE_URL}/api/admin/events")
        assert r.status_code == 200
        data = r.json()
        events = data.get("events", data)
        assert isinstance(events, list) or isinstance(events, dict)


# -------- 9. Persistence across restart --------

class TestPersistence:
    def test_admin_token_survives_restart(self, admin_client):
        # baseline
        r0 = admin_client.get(f"{BASE_URL}/api/admin/whoami")
        assert r0.status_code == 200
        # restart
        os.system("sudo supervisorctl restart backend >/dev/null 2>&1")
        # wait for backend
        deadline = time.time() + 45
        while time.time() < deadline:
            try:
                h = requests.get(f"{BASE_URL}/api/health", timeout=3)
                if h.status_code == 200:
                    break
            except Exception:
                pass
            time.sleep(1.5)
        # verify admin token still works
        r1 = admin_client.get(f"{BASE_URL}/api/admin/whoami")
        assert r1.status_code == 200, r1.text
        assert r1.json()["profile"] == "admin"


# -------- 10. Frontend --------

class TestFrontend:
    def test_dashboard_contains_v31_nav(self, client):
        r = client.get(f"{BASE_URL}/")
        assert r.status_code == 200
        html = r.text
        assert "BRIXBY" in html
        # new v3.1 nav items
        assert "Profiles" in html, "dashboard should expose Profiles nav"
        assert "Voice" in html, "dashboard should expose Voice nav"
