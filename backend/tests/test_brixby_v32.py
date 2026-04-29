"""BRIXBY v3.2 backend API tests.

Focus: Rules engine CRUD + dry-run + event firing, HA device-map,
STT engines/config/download, Telegram webhook setup+receive+rotate,
persistence across restart.
"""
import os
import time
import pytest
import requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL").rstrip("/")
ADMIN_TOKEN = "brixby-admin-dev-2026"
MOD_TOKEN = "brixby-mod-dev-2026"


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


# -------- 1. Rules CRUD --------

class TestRulesCRUD:
    def test_create_rule(self, admin_client):
        payload = {
            "name": "TEST_Auto-block",
            "enabled": True,
            "trigger": {"event": "new_device_seen"},
            "conditions": [{"type": "always"}],
            "actions": [{"type": "block", "target": "${event.ip}"}],
            "needs_approval": False,
        }
        r = admin_client.post(f"{BASE_URL}/api/admin/rules/", json=payload)
        assert r.status_code == 200, r.text
        data = r.json()
        assert data.get("ok") is True
        assert "rule" in data
        assert "id" in data["rule"]
        assert data["rule"]["name"] == "TEST_Auto-block"
        # stash id on class
        TestRulesCRUD.rule_id = data["rule"]["id"]

    def test_list_rules(self, admin_client):
        r = admin_client.get(f"{BASE_URL}/api/admin/rules/")
        assert r.status_code == 200
        rules = r.json().get("rules", [])
        assert isinstance(rules, list)
        assert len(rules) >= 1
        ids = [ru.get("id") for ru in rules]
        assert getattr(TestRulesCRUD, "rule_id", None) in ids

    def test_update_rule_in_place(self, admin_client):
        # update the rule we just created
        rid = getattr(TestRulesCRUD, "rule_id")
        # get current list length
        r0 = admin_client.get(f"{BASE_URL}/api/admin/rules/")
        n_before = len(r0.json().get("rules", []))
        payload = {
            "id": rid,
            "name": "TEST_Auto-block-renamed",
            "enabled": True,
            "trigger": {"event": "new_device_seen"},
            "conditions": [{"type": "always"}],
            "actions": [{"type": "block", "target": "${event.ip}"}],
            "needs_approval": False,
        }
        r = admin_client.post(f"{BASE_URL}/api/admin/rules/", json=payload)
        assert r.status_code == 200, r.text
        assert r.json()["rule"]["id"] == rid
        assert r.json()["rule"]["name"] == "TEST_Auto-block-renamed"
        # list length unchanged
        r2 = admin_client.get(f"{BASE_URL}/api/admin/rules/")
        assert len(r2.json().get("rules", [])) == n_before

    def test_delete_rule(self, admin_client):
        rid = getattr(TestRulesCRUD, "rule_id")
        r = admin_client.delete(f"{BASE_URL}/api/admin/rules/{rid}")
        assert r.status_code == 200, r.text
        # second delete -> 404
        r2 = admin_client.delete(f"{BASE_URL}/api/admin/rules/{rid}")
        assert r2.status_code == 404

    def test_dry_run(self, admin_client):
        rule = {
            "name": "TEST_dry",
            "enabled": True,
            "trigger": {"event": "new_device_seen"},
            "conditions": [{"type": "always"}],
            "actions": [{"type": "block", "target": "${event.ip}"}],
            "needs_approval": False,
        }
        r = admin_client.post(
            f"{BASE_URL}/api/admin/rules/test",
            json={"rule": rule, "event": "new_device_seen",
                  "details": {"ip": "192.168.1.99"}},
        )
        assert r.status_code == 200, r.text
        data = r.json()
        assert data.get("trigger_match") is True
        assert data.get("conditions_pass") is True
        assert data.get("would_execute") is True
        planned = data.get("planned_actions") or []
        assert len(planned) == 1
        assert planned[0].get("type") == "block"
        assert planned[0].get("target") == "192.168.1.99"  # placeholder substituted

    def test_mod_forbidden(self, mod_client):
        r = mod_client.get(f"{BASE_URL}/api/admin/rules/")
        assert r.status_code == 403, r.text

    def test_rule_fires_on_event_no_crash(self, admin_client, client):
        # Create an announce rule
        payload = {
            "name": "TEST_announce",
            "enabled": True,
            "trigger": {"event": "new_device_seen"},
            "conditions": [{"type": "always"}],
            "actions": [{"type": "announce", "text": "hi"}],
            "needs_approval": False,
        }
        r = admin_client.post(f"{BASE_URL}/api/admin/rules/", json=payload)
        assert r.status_code == 200
        rid = r.json()["rule"]["id"]
        # Trigger via HA webhook event endpoint
        tok_info = admin_client.get(f"{BASE_URL}/api/admin/ha/webhook-info")
        tok = tok_info.json()["webhook_token"]
        r_ev = client.post(
            f"{BASE_URL}/api/ha/webhook/event",
            headers={"X-Brixby-Token": tok, "Content-Type": "application/json"},
            json={"event": "new_device_seen", "details": {"ip": "192.168.1.200"}},
        )
        assert r_ev.status_code == 200, r_ev.text
        # Cleanup
        admin_client.delete(f"{BASE_URL}/api/admin/rules/{rid}")


# -------- 2. HA device map --------

class TestHaDeviceMap:
    def test_get_map(self, admin_client):
        r = admin_client.get(f"{BASE_URL}/api/devices/ha-map")
        assert r.status_code == 200
        data = r.json()
        assert "map" in data
        assert isinstance(data["map"], dict)

    def test_post_invalid_action_format(self, admin_client):
        payload = {
            "identifier": "192.168.1.77",
            "entity_id": "switch.eero_test",
            "block_action": "switchturn_off",  # missing dot
            "allow_action": "switch.turn_on",
        }
        r = admin_client.post(f"{BASE_URL}/api/devices/ha-map", json=payload)
        assert r.status_code == 400, r.text

    def test_post_valid_and_lookup(self, admin_client):
        payload = {
            "identifier": "192.168.1.77",
            "entity_id": "switch.eero_test",
            "block_action": "switch.turn_off",
            "allow_action": "switch.turn_on",
        }
        r = admin_client.post(f"{BASE_URL}/api/devices/ha-map", json=payload)
        assert r.status_code == 200, r.text
        assert r.json().get("ok") is True
        assert r.json().get("identifier") == "192.168.1.77"
        r2 = admin_client.get(f"{BASE_URL}/api/devices/ha-map")
        assert "192.168.1.77" in r2.json().get("map", {})

    def test_delete(self, admin_client):
        r = admin_client.delete(f"{BASE_URL}/api/devices/ha-map/192.168.1.77")
        assert r.status_code == 200, r.text
        r2 = admin_client.get(f"{BASE_URL}/api/devices/ha-map")
        assert "192.168.1.77" not in r2.json().get("map", {})

    def test_block_flow_with_ha_map(self, admin_client):
        # Add mapping for 192.168.1.50
        admin_client.post(f"{BASE_URL}/api/devices/ha-map", json={
            "identifier": "192.168.1.50",
            "entity_id": "switch.eero_kitchen_pause",
            "block_action": "switch.turn_off",
            "allow_action": "switch.turn_on",
        })
        r = admin_client.post(f"{BASE_URL}/api/devices/block",
                              json={"device": "192.168.1.50"})
        assert r.status_code == 200, r.text
        data = r.json()
        # ok True whether HA reachable or not
        assert data.get("blocked") == "192.168.1.50"


# -------- 3. STT engines + config --------

class TestSTT:
    def test_engines_list(self, admin_client):
        r = admin_client.get(f"{BASE_URL}/api/voice/stt/engines")
        assert r.status_code == 200, r.text
        data = r.json()
        engines = data.get("engines", [])
        assert isinstance(engines, list)
        assert len(engines) == 3
        by_id = {e["id"]: e for e in engines}
        assert "openwakeword" in by_id
        assert "vosk" in by_id
        assert "faster-whisper" in by_id
        # openwakeword ships models built-in
        oww = by_id["openwakeword"]
        assert oww.get("available") is True
        assert len(oww.get("models", [])) >= 3
        # vosk available (python package installed; models downloadable)
        vosk = by_id["vosk"]
        assert vosk.get("available") is True
        assert len(vosk.get("models", [])) >= 3
        # faster-whisper: package NOT installed per PRD
        fw = by_id["faster-whisper"]
        assert fw.get("available") is False
        assert fw.get("reason")  # some import error reason

    def test_config_roundtrip(self, admin_client):
        r = admin_client.get(f"{BASE_URL}/api/voice/stt/config")
        assert r.status_code == 200
        cfg = r.json()
        assert "engine" in cfg or "wake_word" in cfg or "model_id" in cfg
        # Save
        r2 = admin_client.post(f"{BASE_URL}/api/voice/stt/config", json={
            "engine": "vosk", "wake_word": "hey brixby",
            "model_id": "vosk-model-small-en-us-0.15",
        })
        assert r2.status_code == 200, r2.text
        # Verify
        r3 = admin_client.get(f"{BASE_URL}/api/voice/stt/config")
        cfg = r3.json()
        # config shape may be {engine,wake_word,model_id} or nested
        flat = cfg.get("config") if isinstance(cfg.get("config"), dict) else cfg
        assert flat.get("engine") == "vosk"
        assert flat.get("wake_word") == "hey brixby"
        assert flat.get("model_id") == "vosk-model-small-en-us-0.15"

    def test_download_builtin(self, admin_client):
        r = admin_client.post(f"{BASE_URL}/api/voice/stt/download", json={
            "engine": "openwakeword", "model_id": "alexa",
        })
        assert r.status_code == 200, r.text
        data = r.json()
        assert data.get("ok") is True
        assert data.get("builtin") is True

    def test_mod_cannot_set_config(self, mod_client):
        r = mod_client.post(f"{BASE_URL}/api/voice/stt/config", json={
            "engine": "vosk", "wake_word": "hey brixby",
            "model_id": "vosk-model-small-en-us-0.15",
        })
        assert r.status_code == 403, r.text


# -------- 4. Telegram webhook --------

class TestTelegram:
    def test_set_telegram_creds(self, admin_client):
        r = admin_client.post(f"{BASE_URL}/api/admin/telegram", json={
            "token": "FAKE_BOT_TOKEN:abc", "chat_id": "12345",
        })
        assert r.status_code == 200, r.text

    def test_register_webhook_structure(self, admin_client):
        r = admin_client.post(f"{BASE_URL}/api/admin/telegram/webhook",
                              json={"base_url": "https://example.com"})
        assert r.status_code == 200, r.text
        data = r.json()
        # telegram call expected to fail (fake token) but structure must be valid
        assert "ok" in data
        assert "telegram_response" in data
        assert "webhook_url" in data
        assert "webhook_token" in data
        assert data["webhook_url"].endswith(data["webhook_token"])
        TestTelegram.webhook_token = data["webhook_token"]

    def test_webhook_wrong_token_rejected(self, client):
        r = client.post(f"{BASE_URL}/api/telegram/webhook/wrong-token",
                        json={"callback_query": {"data": "a:x", "id": "1"}})
        assert r.status_code == 401

    def test_webhook_callback_unknown_approval(self, client):
        tok = getattr(TestTelegram, "webhook_token", None)
        assert tok, "need webhook_token from previous test"
        r = client.post(f"{BASE_URL}/api/telegram/webhook/{tok}", json={
            "callback_query": {
                "data": "a:nonexistent-id", "id": "123",
                "message": {"chat": {"id": 1}, "message_id": 1},
            }
        })
        assert r.status_code == 200, r.text
        # response should be ok:true (route always returns ok even when action fails)
        assert r.json().get("ok") is True

    def test_rotate_webhook_token(self, admin_client, client):
        old = getattr(TestTelegram, "webhook_token", None)
        r = admin_client.post(
            f"{BASE_URL}/api/admin/rotate/telegram-webhook-token")
        assert r.status_code == 200, r.text
        new = r.json().get("telegram_webhook_token")
        assert new and new != old
        # old token rejected
        r_old = client.post(f"{BASE_URL}/api/telegram/webhook/{old}",
                            json={"callback_query": {"data": "a:x", "id": "1"}})
        assert r_old.status_code == 401
        # new token accepted
        r_new = client.post(f"{BASE_URL}/api/telegram/webhook/{new}",
                            json={"callback_query": {
                                "data": "a:whatever", "id": "1",
                                "message": {"chat": {"id": 1}, "message_id": 1}
                            }})
        assert r_new.status_code == 200


# -------- 5. Persistence across restart --------

class TestPersistence:
    def test_rules_and_map_and_stt_survive_restart(self, admin_client):
        # Seed: one rule + one ha-map entry + STT config
        admin_client.post(f"{BASE_URL}/api/admin/rules/", json={
            "name": "TEST_persist",
            "trigger": {"event": "new_device_seen"},
            "conditions": [{"type": "always"}],
            "actions": [{"type": "announce", "text": "x"}],
        })
        admin_client.post(f"{BASE_URL}/api/devices/ha-map", json={
            "identifier": "10.0.0.99",
            "entity_id": "switch.persist_test",
            "block_action": "switch.turn_off",
            "allow_action": "switch.turn_on",
        })
        admin_client.post(f"{BASE_URL}/api/voice/stt/config", json={
            "engine": "vosk", "wake_word": "hey brixby",
            "model_id": "vosk-model-small-en-us-0.15",
        })

        # Restart
        os.system("sudo supervisorctl restart backend >/dev/null 2>&1")
        deadline = time.time() + 60
        while time.time() < deadline:
            try:
                h = requests.get(f"{BASE_URL}/api/health", timeout=3)
                if h.status_code == 200:
                    break
            except Exception:
                pass
            time.sleep(1.5)

        # Verify rules survived
        r = admin_client.get(f"{BASE_URL}/api/admin/rules/")
        assert r.status_code == 200
        names = [ru.get("name") for ru in r.json().get("rules", [])]
        assert "TEST_persist" in names
        # Verify ha-map survived
        r2 = admin_client.get(f"{BASE_URL}/api/devices/ha-map")
        assert "10.0.0.99" in r2.json().get("map", {})
        # Verify STT config survived
        r3 = admin_client.get(f"{BASE_URL}/api/voice/stt/config")
        cfg = r3.json()
        flat = cfg.get("config") if isinstance(cfg.get("config"), dict) else cfg
        assert flat.get("engine") == "vosk"

        # Cleanup
        for ru in r.json().get("rules", []):
            if ru.get("name") == "TEST_persist":
                admin_client.delete(
                    f"{BASE_URL}/api/admin/rules/{ru['id']}")
        admin_client.delete(f"{BASE_URL}/api/devices/ha-map/10.0.0.99")
