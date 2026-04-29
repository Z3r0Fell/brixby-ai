"""BRIXBY v3 backend API tests.

Covers: health, admin auth, config, integrations, backup/restore,
devices, and AI endpoints.  Ollama is expected OFFLINE in the cloud
preview, so ollama_connected=false and chat returning an error string
inside `response` are treated as non-failures.
"""
import os
import pytest
import requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL", "https://611aa121-0851-4e59-ab8b-07352f5d06ca.preview.emergentagent.com").rstrip("/")
ADMIN_TOKEN = "brixby-admin-dev-2026"


# -------- fixtures --------

@pytest.fixture
def client():
    s = requests.Session()
    s.headers.update({"Content-Type": "application/json"})
    return s


@pytest.fixture
def auth_client(client):
    client.headers.update({"Authorization": f"Bearer {ADMIN_TOKEN}"})
    return client


# -------- health / public --------

class TestHealth:
    def test_health(self, client):
        r = client.get(f"{BASE_URL}/api/health")
        assert r.status_code == 200
        data = r.json()
        assert data["version"] == "3.0.0"
        assert data["status"] == "ok"
        assert "ollama" in data

    def test_public_config_configured(self, client):
        r = client.get(f"{BASE_URL}/api/admin/config/public")
        assert r.status_code == 200
        data = r.json()
        assert data["configured"] is True
        assert "wake_word" in data


# -------- auth --------

class TestAdminAuth:
    def test_status_no_auth_returns_401(self, client):
        r = client.get(f"{BASE_URL}/api/admin/status")
        assert r.status_code == 401

    def test_status_invalid_token_returns_401(self, client):
        client.headers.update({"Authorization": "Bearer NOT-VALID-TOKEN"})
        r = client.get(f"{BASE_URL}/api/admin/status")
        assert r.status_code == 401
        assert "Invalid admin token" in r.text

    def test_status_valid_token(self, auth_client):
        r = auth_client.get(f"{BASE_URL}/api/admin/status")
        assert r.status_code == 200
        data = r.json()
        assert data["version"] == "3.0.0"
        assert data["ollama_connected"] is False  # expected in container
        assert "tts" in data and isinstance(data["tts"], dict)
        assert "iptables" in data and isinstance(data["iptables"], dict)


# -------- setup & config --------

class TestSetupAndConfig:
    def test_setup_already_configured_returns_409(self, client):
        r = client.post(
            f"{BASE_URL}/api/admin/setup",
            json={"admin_token": "somethingnew123"},
        )
        assert r.status_code == 409

    def test_models_endpoint(self, auth_client):
        r = auth_client.get(f"{BASE_URL}/api/admin/models")
        assert r.status_code == 200
        data = r.json()
        assert "ollama_url" in data
        assert data["connected"] is False
        assert "current_model" in data
        assert data["models"] == []

    def test_config_update_ollama_model_and_verify(self, auth_client):
        new_model = "llama3.2:3b"  # keep same to avoid side-effects
        r = auth_client.post(
            f"{BASE_URL}/api/admin/config",
            json={"ollama_model": new_model},
        )
        assert r.status_code == 200
        assert r.json().get("ok") is True
        # Verify via status
        r2 = auth_client.get(f"{BASE_URL}/api/admin/status")
        assert r2.status_code == 200
        assert r2.json()["model"] == new_model


# -------- integrations --------

class TestIntegrations:
    def test_ha_config(self, auth_client):
        r = auth_client.post(
            f"{BASE_URL}/api/admin/ha",
            json={"ha_url": "http://ha.local:8123", "ha_token": "TEST_HA_TOKEN_123"},
        )
        assert r.status_code == 200
        assert r.json()["ok"] is True

    def test_telegram_config(self, auth_client):
        r = auth_client.post(
            f"{BASE_URL}/api/admin/telegram",
            json={"token": "TEST_TG_TOKEN", "chat_id": "12345"},
        )
        assert r.status_code == 200
        assert r.json()["ok"] is True

    def test_eero_config(self, auth_client):
        r = auth_client.post(
            f"{BASE_URL}/api/admin/eero",
            json={"email": "test@example.com", "base_url": "http://10.0.4.1:443"},
        )
        assert r.status_code == 200
        assert r.json()["ok"] is True


# -------- backup / restore --------

class TestBackupRestore:
    def test_backup(self, auth_client):
        r = auth_client.get(f"{BASE_URL}/api/admin/backup")
        assert r.status_code == 200
        data = r.json()
        for key in ("brixby", "home_assistant", "telegram", "eero"):
            assert key in data, f"missing key {key} in backup"

    def test_restore(self, auth_client):
        # First grab backup, then restore it back.
        b = auth_client.get(f"{BASE_URL}/api/admin/backup").json()
        r = auth_client.post(
            f"{BASE_URL}/api/admin/restore", json={"backup_data": b}
        )
        assert r.status_code == 200
        assert r.json()["ok"] is True


# -------- devices --------

class TestDevices:
    def test_list_devices(self, auth_client):
        r = auth_client.get(f"{BASE_URL}/api/devices/")
        assert r.status_code == 200
        data = r.json()
        assert "devices" in data
        assert "blocked" in data
        assert "custom_names" in data

    def test_block_device(self, auth_client):
        r = auth_client.post(
            f"{BASE_URL}/api/devices/block", json={"device": "TEST_MAC_aa:bb:cc"}
        )
        assert r.status_code == 200
        body = r.json()
        assert body.get("blocked") == "TEST_MAC_aa:bb:cc"

    def test_allow_device(self, auth_client):
        r = auth_client.post(
            f"{BASE_URL}/api/devices/allow", json={"device": "TEST_MAC_aa:bb:cc"}
        )
        assert r.status_code == 200
        body = r.json()
        assert body.get("allowed") == "TEST_MAC_aa:bb:cc"

    def test_rename_device(self, auth_client):
        r = auth_client.post(
            f"{BASE_URL}/api/devices/rename",
            json={"identifier": "192.168.1.77", "new_name": "TEST_DeviceName"},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        assert body["new_name"] == "TEST_DeviceName"
        # Verify persistence
        r2 = auth_client.get(f"{BASE_URL}/api/devices/")
        assert r2.json()["custom_names"].get("192.168.1.77") == "TEST_DeviceName"


# -------- AI --------

class TestAI:
    def test_history_no_auth(self, client):
        r = client.get(f"{BASE_URL}/api/ai/history")
        assert r.status_code == 200
        assert "history" in r.json()

    def test_chat_empty_prompt_returns_400(self, client):
        r = client.post(f"{BASE_URL}/api/ai/chat", json={"prompt": ""})
        assert r.status_code == 400

    def test_chat_with_prompt_returns_200(self, client):
        # Ollama offline: backend should still 200 with error text inside response.
        r = client.post(
            f"{BASE_URL}/api/ai/chat",
            json={"prompt": "Hello BRIXBY, are you there?"},
            timeout=30,
        )
        assert r.status_code == 200
        data = r.json()
        # Accept either a `response` key or something structured
        assert isinstance(data, dict)


# -------- Frontend root --------

class TestFrontend:
    def test_dashboard_served(self, client):
        r = client.get(f"{BASE_URL}/")
        assert r.status_code == 200
        assert "BRIXBY" in r.text or "brixby" in r.text.lower()
