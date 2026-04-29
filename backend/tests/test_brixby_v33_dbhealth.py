"""
BRIXBY v3.3 — DB Health / Integrity / Backup / Repair / Restore tests.

Covers:
- Startup preflight sanity (backend up, /api/health 200, v3.3.0)
- Preflight failure-path (core.db_health.wait_for_mongo raises on unreachable host)
- Index presence (brixby_* on events + tasks; default _id_ on state)
- /api/admin/db/health  — auth, admin + mod read access, payload shape
- /api/admin/db/validate — quick + full, admin-only
- /api/admin/db/backup  — admin-only, creates mongodump snapshot dir, prune to 3
- /api/admin/db/restore — missing path error, valid path restore
- /api/admin/db/repair  — creates pre-repair snapshot, data survives
- Persistence across supervisor restart (admin token + dashboard_extensions)
- Version-drift audit across public endpoints
"""
import os
import time
import subprocess
import pytest
import requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL", "").rstrip("/")
if not BASE_URL:
    # Fallback to .env file if env var not injected into pytest process
    try:
        for ln in open("/app/frontend/.env"):
            if ln.startswith("REACT_APP_BACKEND_URL="):
                BASE_URL = ln.split("=", 1)[1].strip().rstrip("/")
                break
    except Exception:
        pass

ADMIN = "brixby-admin-dev-2026"
MOD = "brixby-mod-dev-2026"


def _h(token):
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


# --------- Preflight / health sanity ----------
class TestPreflight:
    def test_api_health_ok(self):
        r = requests.get(f"{BASE_URL}/api/health", timeout=10)
        assert r.status_code == 200
        data = r.json()
        assert data.get("status") == "ok"
        assert data.get("version") == "3.3.0"

    def test_wait_for_mongo_raises_on_unreachable(self):
        """Simulate Mongo unreachable without affecting real DB."""
        script = (
            "import sys,os;sys.path.insert(0,'/app');"
            "os.environ['MONGO_URL']='mongodb://nowhere:9999';"
            "from core.db_health import wait_for_mongo\n"
            "try:\n"
            "    wait_for_mongo(timeout_seconds=3)\n"
            "    print('FAIL')\n"
            "except RuntimeError as e:\n"
            "    print('OK:', str(e)[:80])"
        )
        out = subprocess.run(
            ["python3", "-c", script], capture_output=True, text=True, timeout=15
        )
        assert "OK:" in out.stdout
        assert "MongoDB not ready after 3s" in out.stdout

    def test_backend_log_shows_preflight(self):
        try:
            with open("/var/log/supervisor/backend.out.log") as f:
                log = f.read()
        except FileNotFoundError:
            pytest.skip("backend log not accessible")
        # Either current run or a previous run should show the preflight markers
        assert "MongoDB ready in" in log
        assert "Indexes verified" in log


# --------- Indexes ----------
class TestIndexes:
    def _idx(self, coll):
        out = subprocess.run(
            ["mongosh", "--quiet", "brixby", "--eval",
             f"db.{coll}.getIndexes().forEach(i=>print(i.name))"],
            capture_output=True, text=True, timeout=10
        )
        return [ln.strip() for ln in out.stdout.splitlines() if ln.strip()]

    def test_events_has_brixby_t(self):
        assert "brixby_events_t" in self._idx("events")

    def test_tasks_has_brixby_indexes(self):
        names = self._idx("tasks")
        assert "brixby_tasks_id" in names
        assert "brixby_tasks_status" in names
        assert "brixby_tasks_requested_at" in names

    def test_state_has_primary_id(self):
        # state's _id index is Mongo's default _id_ (cannot be named brixby_*)
        assert "_id_" in self._idx("state")


# --------- /api/admin/db/health ----------
class TestDbHealthEndpoint:
    def test_requires_auth(self):
        r = requests.get(f"{BASE_URL}/api/admin/db/health", timeout=10)
        assert r.status_code == 401

    def test_admin_can_read(self):
        r = requests.get(f"{BASE_URL}/api/admin/db/health",
                         headers=_h(ADMIN), timeout=15)
        assert r.status_code == 200
        d = r.json()
        assert d.get("ok") is True
        assert d.get("db_name") == "brixby"
        assert "mongo_version" in d
        assert "collections" in d and "objects" in d
        assert "data_size_bytes" in d and "storage_size_bytes" in d and "index_size_bytes" in d
        pc = d.get("per_collection", {})
        for c in ("state", "events", "tasks"):
            assert c in pc and "count" in pc[c] and "indexes" in pc[c]
        sok = d.get("state_ok", {})
        assert sok.get("ok") is True
        assert sok.get("has_admin_token") is True
        # state_ok.version is whatever version the stored state doc has.
        # Spec requires the field to be present; drift is reported separately.
        assert "version" in sok
        assert isinstance(d.get("snapshots"), list)

    def test_mod_can_read(self):
        r = requests.get(f"{BASE_URL}/api/admin/db/health",
                         headers=_h(MOD), timeout=15)
        assert r.status_code == 200
        assert r.json().get("ok") is True


# --------- /api/admin/db/validate ----------
class TestDbValidate:
    def test_quick_validate_admin(self):
        r = requests.post(f"{BASE_URL}/api/admin/db/validate?full=false",
                          headers=_h(ADMIN), timeout=30)
        assert r.status_code == 200
        d = r.json()
        assert d.get("ok") is True
        assert d.get("full") is False
        cols = d.get("collections", {})
        for c in ("state", "events", "tasks"):
            assert cols.get(c, {}).get("valid") is True

    def test_full_validate_admin(self):
        r = requests.post(f"{BASE_URL}/api/admin/db/validate?full=true",
                          headers=_h(ADMIN), timeout=60)
        assert r.status_code == 200
        d = r.json()
        assert d.get("ok") is True
        assert d.get("full") is True
        cols = d.get("collections", {})
        for c in ("state", "events", "tasks"):
            entry = cols.get(c, {})
            assert entry.get("valid") is True
            assert "n_records" in entry
            assert "n_indexes" in entry

    def test_validate_mod_forbidden(self):
        r = requests.post(f"{BASE_URL}/api/admin/db/validate",
                          headers=_h(MOD), timeout=10)
        assert r.status_code == 403


# --------- /api/admin/db/backup ----------
class TestDbBackup:
    def test_backup_admin_creates_snapshot(self):
        r = requests.post(f"{BASE_URL}/api/admin/db/backup",
                          headers=_h(ADMIN), timeout=30)
        assert r.status_code == 200
        d = r.json()
        assert d.get("ok") is True
        assert d.get("method") == "mongodump"
        path = d.get("path")
        assert path and path.startswith("/app/.brixby_data/db_snapshots/snap-")
        assert os.path.isdir(path)
        bson_files = [f for f in os.listdir(os.path.join(path, "brixby"))
                      if f.endswith(".bson")]
        assert len(bson_files) >= 1

    def test_backup_mod_forbidden(self):
        r = requests.post(f"{BASE_URL}/api/admin/db/backup",
                          headers=_h(MOD), timeout=10)
        assert r.status_code == 403

    def test_backup_twice_creates_two_dirs(self):
        r1 = requests.post(f"{BASE_URL}/api/admin/db/backup",
                           headers=_h(ADMIN), timeout=30).json()
        time.sleep(1.2)
        r2 = requests.post(f"{BASE_URL}/api/admin/db/backup",
                           headers=_h(ADMIN), timeout=30).json()
        assert r1["path"] != r2["path"]
        assert os.path.isdir(r1["path"]) and os.path.isdir(r2["path"])


# --------- Snapshot prune (max 3) ----------
class TestSnapshotPrune:
    def test_prune_keeps_three(self):
        # Create 4 snapshots with 1s gaps (filenames distinct)
        for _ in range(4):
            r = requests.post(f"{BASE_URL}/api/admin/db/backup",
                              headers=_h(ADMIN), timeout=30)
            assert r.status_code == 200
            time.sleep(1.2)
        # Health should report <=3 snapshots in its snapshots array
        h = requests.get(f"{BASE_URL}/api/admin/db/health",
                         headers=_h(ADMIN), timeout=15).json()
        snaps = h.get("snapshots", [])
        assert len(snaps) <= 3, f"expected <=3 snapshots, got {len(snaps)}: {snaps}"
        # Disk check (may contain pre-repair-* entries too, so count snap-*)
        disk = [x for x in os.listdir("/app/.brixby_data/db_snapshots/")
                if x.startswith("snap-")]
        assert len(disk) <= 3, f"expected <=3 snap-* dirs, got: {disk}"


# --------- /api/admin/db/restore ----------
class TestDbRestore:
    def test_restore_nonexistent_path(self):
        r = requests.post(f"{BASE_URL}/api/admin/db/restore",
                          headers=_h(ADMIN),
                          json={"snapshot_path": "/nonexistent"}, timeout=15)
        # Endpoint returns ok:false in body (not 4xx)
        assert r.status_code == 200
        d = r.json()
        assert d.get("ok") is False
        assert "snapshot path not found" in (d.get("error") or "").lower()

    def test_restore_valid_path(self):
        # Create a fresh snapshot and restore from it
        b = requests.post(f"{BASE_URL}/api/admin/db/backup",
                          headers=_h(ADMIN), timeout=30).json()
        snap = b["path"]
        r = requests.post(f"{BASE_URL}/api/admin/db/restore",
                          headers=_h(ADMIN),
                          json={"snapshot_path": snap}, timeout=60)
        assert r.status_code == 200
        d = r.json()
        assert d.get("ok") is True
        assert d.get("method") == "mongorestore"
        # Health still valid after restore
        h = requests.get(f"{BASE_URL}/api/admin/db/health",
                         headers=_h(ADMIN), timeout=15).json()
        assert h.get("state_ok", {}).get("ok") is True


# --------- /api/admin/db/repair (one-shot) ----------
class TestDbRepair:
    def test_repair_once_creates_pre_snapshot(self):
        r = requests.post(f"{BASE_URL}/api/admin/db/repair",
                          headers=_h(ADMIN), timeout=120)
        assert r.status_code == 200
        d = r.json()
        assert d.get("ok") is True
        assert d.get("snapshot", {}).get("ok") is True
        assert "re-inserted" in (d.get("note") or "")
        # pre-repair-* appears in snapshots listing
        h = requests.get(f"{BASE_URL}/api/admin/db/health",
                         headers=_h(ADMIN), timeout=15).json()
        snaps = h.get("snapshots", [])
        assert any("pre-repair-" in s for s in snaps), f"snaps={snaps}"


# --------- Persistence across supervisor restart ----------
class TestPersistence:
    def test_survives_restart(self):
        # Capture pre-restart state
        pre_rules = requests.get(f"{BASE_URL}/api/admin/rules/",
                                 headers=_h(ADMIN), timeout=10)
        pre_count = len(pre_rules.json()) if pre_rules.status_code == 200 else 0
        pre_ext = requests.get(f"{BASE_URL}/api/tasks/dashboard/extensions",
                               headers=_h(ADMIN), timeout=10)
        pre_ext_count = len(pre_ext.json()) if pre_ext.status_code == 200 else 0

        subprocess.run(["sudo", "supervisorctl", "restart", "backend"],
                       capture_output=True, text=True, timeout=30)

        # Poll for readiness — wait for auth-protected endpoint too
        time.sleep(3)
        for _ in range(30):
            try:
                h = requests.get(f"{BASE_URL}/api/admin/status",
                                 headers=_h(ADMIN), timeout=5)
                if h.status_code == 200:
                    break
            except Exception:
                pass
            time.sleep(1)

        # Admin token still works
        r = requests.get(f"{BASE_URL}/api/admin/status",
                         headers=_h(ADMIN), timeout=10)
        assert r.status_code == 200

        post_rules = requests.get(f"{BASE_URL}/api/admin/rules/",
                                  headers=_h(ADMIN), timeout=10)
        assert post_rules.status_code == 200
        assert len(post_rules.json()) == pre_count

        post_ext = requests.get(f"{BASE_URL}/api/tasks/dashboard/extensions",
                                headers=_h(ADMIN), timeout=10)
        assert post_ext.status_code == 200
        assert len(post_ext.json()) == pre_ext_count


# --------- Version drift audit ----------
class TestVersionDrift:
    ENDPOINTS = [
        "/api/health",
        "/api/admin/status",
        "/api/admin/config/public",
        "/api/admin/backup",
    ]

    @pytest.mark.parametrize("ep", ENDPOINTS)
    def test_version_is_3_3_0(self, ep):
        r = requests.get(f"{BASE_URL}{ep}", headers=_h(ADMIN), timeout=15)
        assert r.status_code == 200, f"{ep} -> {r.status_code}"
        try:
            d = r.json()
        except Exception:
            pytest.skip(f"{ep} did not return json")
        # Versions can appear at top-level or nested; search recursively
        def find_versions(obj, path="root"):
            found = []
            if isinstance(obj, dict):
                for k, v in obj.items():
                    if k == "version" and isinstance(v, str):
                        found.append((f"{path}.{k}", v))
                    found.extend(find_versions(v, f"{path}.{k}"))
            elif isinstance(obj, list):
                for i, it in enumerate(obj):
                    found.extend(find_versions(it, f"{path}[{i}]"))
            return found
        versions = find_versions(d)
        assert versions, f"{ep}: no version field found"
        for pth, v in versions:
            assert v.startswith("3.3"), f"{ep} {pth}={v!r} (expected 3.3.x)"
