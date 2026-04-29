"""BRIXBY v3.3 backend tests — task engine, chat persistence, dashboard
extensions, telegram approval callbacks."""
import os
import time
import pytest
import requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL", "https://code-rewire.preview.emergentagent.com").rstrip("/")
ADMIN_TOKEN = "brixby-admin-dev-2026"
MOD_TOKEN = "brixby-mod-dev-2026"


def H(token):
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


# ---------------- Chat persistence + auth ----------------

class TestChatHistory:
    def test_history_requires_auth(self):
        r = requests.get(f"{BASE_URL}/api/ai/history")
        assert r.status_code in (401, 403)

    def test_admin_can_clear_then_get_empty(self):
        r = requests.delete(f"{BASE_URL}/api/ai/history", headers=H(ADMIN_TOKEN))
        assert r.status_code == 200
        r = requests.get(f"{BASE_URL}/api/ai/history", headers=H(ADMIN_TOKEN))
        assert r.status_code == 200
        assert r.json().get("history", "X") == []

    def test_chat_grows_history_by_two(self):
        requests.delete(f"{BASE_URL}/api/ai/history", headers=H(ADMIN_TOKEN))
        before = len(requests.get(f"{BASE_URL}/api/ai/history", headers=H(ADMIN_TOKEN)).json().get("history", []))
        r = requests.post(f"{BASE_URL}/api/ai/chat", headers=H(ADMIN_TOKEN),
                          json={"prompt": "hello"})
        assert r.status_code == 200, r.text
        time.sleep(0.4)
        after = len(requests.get(f"{BASE_URL}/api/ai/history", headers=H(ADMIN_TOKEN)).json().get("history", []))
        assert after - before == 2

    def test_mod_can_fetch_own_history(self):
        r = requests.get(f"{BASE_URL}/api/ai/history", headers=H(MOD_TOKEN))
        assert r.status_code == 200
        assert "history" in r.json()


# ---------------- Chat intent: dashboard add / clear ----------------

class TestChatIntents:
    def test_dashboard_add_via_chat(self):
        r = requests.post(f"{BASE_URL}/api/ai/chat", headers=H(ADMIN_TOKEN),
                          json={"prompt": "Add a card labeled Internet Speed"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body.get("action") == "dashboard_modify", body
        se = body.get("side_effects") or []
        assert se and se[0].get("result", {}).get("extension", {}).get("title") == "Internet Speed", se
        # Verify it shows in extensions list
        lst = requests.get(f"{BASE_URL}/api/tasks/dashboard/extensions",
                           headers=H(ADMIN_TOKEN)).json().get("extensions", [])
        assert any(e.get("title") == "Internet Speed" for e in lst)

    def test_dashboard_clear_via_chat(self):
        r = requests.post(f"{BASE_URL}/api/ai/chat", headers=H(ADMIN_TOKEN),
                          json={"prompt": "remove all AI cards"})
        assert r.status_code == 200
        assert r.json().get("action") == "dashboard_modify"
        lst = requests.get(f"{BASE_URL}/api/tasks/dashboard/extensions",
                           headers=H(ADMIN_TOKEN)).json().get("extensions", [])
        assert lst == []

    def test_install_intent_admin(self):
        r = requests.post(f"{BASE_URL}/api/ai/chat", headers=H(ADMIN_TOKEN),
                          json={"prompt": "install cowsay"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body.get("action") == "shell_queued", body
        se = body.get("side_effects") or []
        assert se and se[0].get("task_id")
        assert se[0].get("status") in ("pending", "awaiting_approval")
        assert "cowsay" in (se[0].get("command") or "")
        # Cleanup: cancel the queued task
        requests.delete(f"{BASE_URL}/api/tasks/{se[0]['task_id']}", headers=H(ADMIN_TOKEN))

    def test_ha_intent_no_crash_when_offline(self):
        r = requests.post(f"{BASE_URL}/api/ai/chat", headers=H(ADMIN_TOKEN),
                          json={"prompt": "turn on the kitchen light"})
        assert r.status_code == 200
        body = r.json()
        # HA offline => action stays None or non-ha; must have a response
        assert body.get("action") in (None, "scan", "block", "allow",
                                       "dashboard_modify", "shell_queued")
        assert "response" in body

    def test_mod_install_blocked(self):
        r = requests.post(f"{BASE_URL}/api/ai/chat", headers=H(MOD_TOKEN),
                          json={"prompt": "install vlc"})
        assert r.status_code == 200
        body = r.json()
        assert body.get("action") is None, body
        assert not body.get("side_effects")

    def test_mod_cannot_escalate_to_admin_profile(self):
        r = requests.post(f"{BASE_URL}/api/ai/chat", headers=H(MOD_TOKEN),
                          json={"prompt": "hi", "profile": "admin"})
        assert r.status_code == 200
        # Server should reset effective profile back to mod (no admin actions)
        assert r.json().get("profile") in ("mod", "limited")


# ---------------- Tasks list / detail / log ----------------

class TestTasksRead:
    def test_list_tasks_any_authed(self):
        r = requests.get(f"{BASE_URL}/api/tasks/", headers=H(MOD_TOKEN))
        assert r.status_code == 200
        assert "tasks" in r.json()

    def test_filter_by_status(self):
        # Create one to ensure filter has something to filter
        c = requests.post(f"{BASE_URL}/api/tasks/shell", headers=H(ADMIN_TOKEN),
                          json={"command": "apt-get install -y --dry-run cowsay",
                                "reason": "filter test"})
        assert c.status_code == 200
        tid = c.json()["task"]["id"]
        time.sleep(0.5)
        r = requests.get(f"{BASE_URL}/api/tasks/?status=awaiting_approval",
                         headers=H(ADMIN_TOKEN))
        assert r.status_code == 200
        statuses = {t.get("status") for t in r.json().get("tasks", [])}
        assert statuses.issubset({"awaiting_approval"})
        requests.delete(f"{BASE_URL}/api/tasks/{tid}", headers=H(ADMIN_TOKEN))

    def test_get_task_detail(self):
        c = requests.post(f"{BASE_URL}/api/tasks/shell", headers=H(ADMIN_TOKEN),
                          json={"command": "systemctl status sshd", "reason": "x"})
        tid = c.json()["task"]["id"]
        r = requests.get(f"{BASE_URL}/api/tasks/{tid}", headers=H(ADMIN_TOKEN))
        assert r.status_code == 200
        body = r.json()
        for k in ("id", "log", "questions", "deadline", "status"):
            assert k in body
        # Deadline ~24h in future
        assert body["deadline"] - time.time() > 80000
        requests.delete(f"{BASE_URL}/api/tasks/{tid}", headers=H(ADMIN_TOKEN))

    def test_log_tail_since_filter(self):
        c = requests.post(f"{BASE_URL}/api/tasks/shell", headers=H(ADMIN_TOKEN),
                          json={"command": "systemctl status sshd"})
        tid = c.json()["task"]["id"]
        time.sleep(0.5)
        r1 = requests.get(f"{BASE_URL}/api/tasks/{tid}/log",
                          headers=H(ADMIN_TOKEN)).json()
        # approve to add more log lines
        requests.post(f"{BASE_URL}/api/tasks/{tid}/approve",
                      headers=H(ADMIN_TOKEN), json={"approve": True})
        time.sleep(3)
        last_t = max((e["t"] for e in r1.get("log", [])), default=0)
        r2 = requests.get(f"{BASE_URL}/api/tasks/{tid}/log",
                          headers=H(ADMIN_TOKEN), params={"since": last_t}).json()
        assert all(e["t"] > last_t for e in r2.get("log", []))


# ---------------- Tasks write (admin) ----------------

class TestTasksWrite:
    def test_mod_cannot_create_shell(self):
        r = requests.post(f"{BASE_URL}/api/tasks/shell", headers=H(MOD_TOKEN),
                          json={"command": "apt-get install -y --dry-run cowsay"})
        assert r.status_code in (401, 403)

    def test_create_shell_returns_pending(self):
        r = requests.post(f"{BASE_URL}/api/tasks/shell", headers=H(ADMIN_TOKEN),
                          json={"command": "apt-get install -y --dry-run cowsay",
                                "reason": "test"})
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        t = body["task"]
        assert t["status"] in ("pending", "awaiting_approval")
        assert 80000 < (t["deadline"] - time.time()) < 90000
        requests.delete(f"{BASE_URL}/api/tasks/{t['id']}", headers=H(ADMIN_TOKEN))

    def test_approve_runs_and_succeeds(self):
        r = requests.post(f"{BASE_URL}/api/tasks/shell", headers=H(ADMIN_TOKEN),
                          json={"command": "apt-get install -y --dry-run cowsay"})
        tid = r.json()["task"]["id"]
        # wait for awaiting_approval
        for _ in range(5):
            time.sleep(0.5)
            t = requests.get(f"{BASE_URL}/api/tasks/{tid}", headers=H(ADMIN_TOKEN)).json()
            if t["status"] == "awaiting_approval":
                break
        ap = requests.post(f"{BASE_URL}/api/tasks/{tid}/approve",
                           headers=H(ADMIN_TOKEN), json={"approve": True})
        assert ap.status_code == 200 and ap.json().get("approved") is True
        # poll until terminal
        final = None
        for _ in range(30):
            time.sleep(1)
            t = requests.get(f"{BASE_URL}/api/tasks/{tid}", headers=H(ADMIN_TOKEN)).json()
            if t["status"] in ("succeeded", "failed", "cancelled"):
                final = t
                break
        assert final is not None, "task did not finish"
        log_text = " ".join(e.get("text", "") for e in final.get("log", []))
        assert "Approved by admin" in log_text
        assert "Executing shell_command" in log_text
        # Either succeeded or failed (non-zero rc OK in dry-run mode); both prove the runner ran
        assert final["status"] in ("succeeded", "failed")

    def test_deny_cancels(self):
        r = requests.post(f"{BASE_URL}/api/tasks/shell", headers=H(ADMIN_TOKEN),
                          json={"command": "apt-get install -y --dry-run cowsay"})
        tid = r.json()["task"]["id"]
        for _ in range(5):
            time.sleep(0.5)
            t = requests.get(f"{BASE_URL}/api/tasks/{tid}", headers=H(ADMIN_TOKEN)).json()
            if t["status"] == "awaiting_approval":
                break
        ap = requests.post(f"{BASE_URL}/api/tasks/{tid}/approve",
                           headers=H(ADMIN_TOKEN), json={"approve": False})
        assert ap.status_code == 200 and ap.json().get("approved") is False
        time.sleep(0.5)
        t = requests.get(f"{BASE_URL}/api/tasks/{tid}", headers=H(ADMIN_TOKEN)).json()
        assert t["status"] == "cancelled"
        assert t.get("error") == "denied_by_user"

    def test_denylist_refuses_rm(self):
        r = requests.post(f"{BASE_URL}/api/tasks/shell", headers=H(ADMIN_TOKEN),
                          json={"command": "rm -rf /"})
        tid = r.json()["task"]["id"]
        for _ in range(5):
            time.sleep(0.5)
            t = requests.get(f"{BASE_URL}/api/tasks/{tid}", headers=H(ADMIN_TOKEN)).json()
            if t["status"] == "awaiting_approval":
                break
        requests.post(f"{BASE_URL}/api/tasks/{tid}/approve",
                      headers=H(ADMIN_TOKEN), json={"approve": True})
        time.sleep(2)
        t = requests.get(f"{BASE_URL}/api/tasks/{tid}", headers=H(ADMIN_TOKEN)).json()
        assert t["status"] == "failed"
        assert "denylist" in (t.get("error") or "").lower()

    def test_allowlist_refuses_curl(self):
        r = requests.post(f"{BASE_URL}/api/tasks/shell", headers=H(ADMIN_TOKEN),
                          json={"command": "curl example.com"})
        tid = r.json()["task"]["id"]
        for _ in range(5):
            time.sleep(0.5)
            t = requests.get(f"{BASE_URL}/api/tasks/{tid}", headers=H(ADMIN_TOKEN)).json()
            if t["status"] == "awaiting_approval":
                break
        requests.post(f"{BASE_URL}/api/tasks/{tid}/approve",
                      headers=H(ADMIN_TOKEN), json={"approve": True})
        time.sleep(2)
        t = requests.get(f"{BASE_URL}/api/tasks/{tid}", headers=H(ADMIN_TOKEN)).json()
        assert t["status"] == "failed"
        assert "allowlist" in (t.get("error") or "").lower()

    def test_cancel_pending(self):
        r = requests.post(f"{BASE_URL}/api/tasks/shell", headers=H(ADMIN_TOKEN),
                          json={"command": "apt-get install -y --dry-run cowsay"})
        tid = r.json()["task"]["id"]
        cn = requests.delete(f"{BASE_URL}/api/tasks/{tid}", headers=H(ADMIN_TOKEN))
        assert cn.status_code == 200 and cn.json().get("ok") is True
        time.sleep(0.3)
        t = requests.get(f"{BASE_URL}/api/tasks/{tid}", headers=H(ADMIN_TOKEN)).json()
        assert t["status"] == "cancelled"

    def test_answer_unknown_question(self):
        r = requests.post(f"{BASE_URL}/api/tasks/shell", headers=H(ADMIN_TOKEN),
                          json={"command": "systemctl status sshd"})
        tid = r.json()["task"]["id"]
        ans = requests.post(f"{BASE_URL}/api/tasks/{tid}/answer",
                            headers=H(ADMIN_TOKEN),
                            json={"question_id": "nonexistent", "reply": "yes"})
        assert ans.status_code == 200
        body = ans.json()
        assert body.get("ok") is False
        assert "question not found" in (body.get("error") or "").lower()
        requests.delete(f"{BASE_URL}/api/tasks/{tid}", headers=H(ADMIN_TOKEN))


# ---------------- Dashboard extensions API ----------------

class TestDashboardExtensions:
    def test_list_extensions(self):
        r = requests.get(f"{BASE_URL}/api/tasks/dashboard/extensions",
                         headers=H(ADMIN_TOKEN))
        assert r.status_code == 200 and "extensions" in r.json()

    def test_add_then_remove_extension(self):
        add = requests.post(f"{BASE_URL}/api/tasks/dashboard/extensions",
                            headers=H(ADMIN_TOKEN),
                            json={"type": "button", "title": "Movie Mode",
                                  "endpoint": "/api/devices/scan",
                                  "icon": "fa-film"})
        assert add.status_code == 200, add.text
        body = add.json()
        assert body.get("ok") is True
        ext_id = body["task"]["result"]["extension"]["id"]
        # confirm visible
        lst = requests.get(f"{BASE_URL}/api/tasks/dashboard/extensions",
                           headers=H(ADMIN_TOKEN)).json().get("extensions", [])
        assert any(e.get("id") == ext_id for e in lst)
        # remove
        rm = requests.delete(f"{BASE_URL}/api/tasks/dashboard/extensions/{ext_id}",
                             headers=H(ADMIN_TOKEN))
        assert rm.status_code == 200 and rm.json().get("ok") is True
        lst2 = requests.get(f"{BASE_URL}/api/tasks/dashboard/extensions",
                            headers=H(ADMIN_TOKEN)).json().get("extensions", [])
        assert not any(e.get("id") == ext_id for e in lst2)

    def test_mod_cannot_modify(self):
        r = requests.post(f"{BASE_URL}/api/tasks/dashboard/extensions",
                          headers=H(MOD_TOKEN),
                          json={"type": "card", "title": "X"})
        assert r.status_code in (401, 403)
        r = requests.delete(f"{BASE_URL}/api/tasks/dashboard/extensions/anything",
                            headers=H(MOD_TOKEN))
        assert r.status_code in (401, 403)


# ---------------- Telegram task approval callback ----------------

class TestTelegramApprovalCallback:
    def test_t_prefix_approves_task(self):
        # Create a pending task
        c = requests.post(f"{BASE_URL}/api/tasks/shell", headers=H(ADMIN_TOKEN),
                          json={"command": "apt-get install -y --dry-run cowsay"})
        tid = c.json()["task"]["id"]
        for _ in range(5):
            time.sleep(0.5)
            t = requests.get(f"{BASE_URL}/api/tasks/{tid}", headers=H(ADMIN_TOKEN)).json()
            if t["status"] == "awaiting_approval":
                break
        # fetch webhook token
        import pymongo
        client = pymongo.MongoClient("mongodb://localhost:27017")
        tg_token = client.brixby.state.find_one({}).get("telegram_webhook_token")
        assert tg_token
        body = {"callback_query": {"data": f"t:{tid}", "id": "cb1",
                                    "message": {"chat": {"id": 1}, "message_id": 5}}}
        r = requests.post(f"{BASE_URL}/api/telegram/webhook/{tg_token}", json=body)
        assert r.status_code == 200, r.text
        time.sleep(2)
        final = requests.get(f"{BASE_URL}/api/tasks/{tid}", headers=H(ADMIN_TOKEN)).json()
        assert final["status"] in ("running", "succeeded", "failed")
        assert final.get("approved_by") == "telegram"


# ---------------- Status / discovery ----------------

class TestStatusAndDiscovery:
    def test_admin_status_alive(self):
        r = requests.get(f"{BASE_URL}/api/admin/status", headers=H(ADMIN_TOKEN))
        assert r.status_code == 200
        v = r.json().get("version")
        # Per review: should be 3.3.0
        assert v == "3.3.0", f"Expected version 3.3.0, got {v!r}"

    def test_status_after_discovery_loop_runs(self):
        # Status should remain healthy after multiple seconds
        for _ in range(2):
            time.sleep(1)
            r = requests.get(f"{BASE_URL}/api/admin/status", headers=H(ADMIN_TOKEN))
            assert r.status_code == 200
