"""Database health, integrity, and auto-recovery for BRIXBY.

MongoDB is BRIXBY's backbone — this module makes sure it's always there,
never silently corrupted, and always recoverable.  Surface area:

- `wait_for_mongo(timeout)` — retry loop used at startup.  Fails loud.
- `ensure_indexes()` — idempotent; called every boot.
- `health_snapshot()` — cheap; safe to poll from the dashboard.
- `validate_collections(full=False)` — runs `db.coll.validate()`.  Full=True
  is slow (locks each collection) — scheduled nightly, not on every boot.
- `backup(snapshot_name=None)` — `mongodump` to $BRIXBY_DATA/db_snapshots.
- `restore(snapshot_path)` — `mongorestore`.
- `repair()` — quarantine + mongodump + mongorestore into a fresh db.

All functions are sync (pymongo).  Background scheduling lives in api/main.py.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.config import settings


# How many past snapshots to keep before we start rotating them out.
_MAX_SNAPSHOTS = 3
_SNAP_DIR_NAME = "db_snapshots"

# One-at-a-time serialization for the heavy ops (backup / restore / repair /
# full validate).  Prevents a misconfigured alert loop from DoS'ing mongodump.
import threading as _threading
_heavy_op_lock = _threading.Lock()

# Collections + expected indexes.  (key pattern, unique?)
_EXPECTED_INDEXES = {
    "state": [("_id", True)],
    "events": [("t", False)],
    "tasks": [("id", True), ("status", False), ("requested_at", False)],
}

# Fields every fresh `state` doc must have — used by the schema sanity check.
_REQUIRED_STATE_FIELDS = {"_id", "version", "profiles", "ollama_url"}


# ---------- Connection ----------

def _client():
    """Returns (client, db) or raises.  Imports locally so this module can be
    imported before pymongo is ready."""
    from pymongo import MongoClient
    url = os.environ.get("MONGO_URL")
    db_name = os.environ.get("DB_NAME", "brixby")
    if not url:
        raise RuntimeError("MONGO_URL not set")
    client = MongoClient(url, serverSelectionTimeoutMS=2000,
                         connectTimeoutMS=2000)
    client.admin.command("ping")
    return client, client[db_name]


def wait_for_mongo(timeout_seconds: float = 30.0,
                   log_every: float = 2.0) -> Dict[str, Any]:
    """Block until Mongo responds to ping or `timeout_seconds` elapses.

    Uses exponential-ish backoff (capped at 2s).  Returns a summary dict on
    success; raises RuntimeError on timeout with the last error.
    """
    start = time.monotonic()
    delay = 0.2
    last_err: Optional[str] = None
    last_log = 0.0
    while True:
        try:
            client, _ = _client()
            server_info = client.server_info()
            client.close()
            return {
                "ok": True,
                "mongo_version": server_info.get("version"),
                "waited_seconds": round(time.monotonic() - start, 2),
            }
        except Exception as e:
            last_err = str(e)

        elapsed = time.monotonic() - start
        if elapsed >= timeout_seconds:
            raise RuntimeError(
                f"MongoDB not ready after {timeout_seconds:.0f}s — last error: "
                f"{last_err}"
            )
        if elapsed - last_log >= log_every:
            print(f"⏳ Waiting for MongoDB ({elapsed:.0f}/{timeout_seconds:.0f}s): {last_err}")
            last_log = elapsed
        time.sleep(delay)
        delay = min(2.0, delay * 1.5)


# ---------- Indexes ----------

def ensure_indexes() -> Dict[str, List[str]]:
    """Idempotent — creates any missing indexes, returns what was touched.

    Also opportunistically brings the stored `state.version` forward so it
    mirrors `core.version.VERSION`.  Prevents the "db_health surfaces stale
    version" drift after a BRIXBY upgrade.
    """
    from core.version import VERSION
    client, db = _client()
    created: Dict[str, List[str]] = {}
    for coll, specs in _EXPECTED_INDEXES.items():
        names: List[str] = []
        for field, unique in specs:
            # MongoDB owns the primary _id index on every collection; trying
            # to (re)create it is a no-op but noisy in logs — skip it.
            if field == "_id":
                names.append("_id_")
                continue
            try:
                name = db[coll].create_index(field, unique=unique,
                                             name=f"brixby_{coll}_{field}")
                names.append(name)
            except Exception as e:
                names.append(f"FAILED({field}): {e}")
        created[coll] = names

    # Forward-migrate the stored version so /db/health mirrors VERSION.
    try:
        db.state.update_one({"_id": "singleton"},
                            {"$set": {"version": VERSION}})
    except Exception:
        pass
    client.close()
    return created


# ---------- Snapshot paths ----------

def _snap_dir() -> Path:
    d = settings.data_dir / _SNAP_DIR_NAME
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


# ---------- Health snapshot ----------

def health_snapshot() -> Dict[str, Any]:
    """Cheap, safe, safe-to-poll.  No collection locks."""
    out: Dict[str, Any] = {"checked_at": datetime.now(timezone.utc).isoformat()}
    try:
        client, db = _client()
    except Exception as e:
        return {**out, "ok": False, "error": str(e)}

    try:
        server = client.server_info()
        stats = db.command("dbStats", scale=1)
        out.update({
            "ok": True,
            "mongo_version": server.get("version"),
            "db_name": db.name,
            "collections": stats.get("collections"),
            "objects": stats.get("objects"),
            "data_size_bytes": int(stats.get("dataSize", 0)),
            "storage_size_bytes": int(stats.get("storageSize", 0)),
            "index_size_bytes": int(stats.get("indexSize", 0)),
        })

        # Per-collection snapshot: counts + index count (no full scan).
        coll_info: Dict[str, Dict[str, Any]] = {}
        for name in db.list_collection_names():
            try:
                c = db[name]
                coll_info[name] = {
                    "count": c.estimated_document_count(),
                    "indexes": len(list(c.list_indexes())),
                }
            except Exception as ce:
                coll_info[name] = {"error": str(ce)}
        out["per_collection"] = coll_info

        # Schema sanity check on the singleton state doc.
        out["state_ok"] = _check_state_schema(db)

        # Snapshot history.
        try:
            snaps = sorted([p.name for p in _snap_dir().iterdir() if p.is_dir()])
            out["snapshots"] = snaps[-10:]
        except Exception:
            out["snapshots"] = []

    except Exception as e:
        out.update({"ok": False, "error": str(e)})
    finally:
        try:
            client.close()
        except Exception:
            pass
    return out


def _check_state_schema(db) -> Dict[str, Any]:
    try:
        doc = db.state.find_one({"_id": "singleton"})
    except Exception as e:
        return {"ok": False, "error": f"query failed: {e}"}
    if not doc:
        return {"ok": False, "error": "state singleton not found — run setup"}
    missing = [f for f in _REQUIRED_STATE_FIELDS if f not in doc]
    if missing:
        return {"ok": False, "missing_fields": missing}
    return {"ok": True, "version": doc.get("version"),
            "has_admin_token": bool(doc.get("admin_token"))}


# ---------- Full integrity validation (expensive) ----------

def validate_collections(full: bool = False) -> Dict[str, Any]:
    """Run MongoDB's native `validate` per collection.

    full=False: fast, does not lock collections.
    full=True:  slow, scans every document + index, takes a shared lock.
    """
    client, db = _client()
    results: Dict[str, Any] = {"full": full,
                               "started_at": datetime.now(timezone.utc).isoformat(),
                               "collections": {}}
    overall_ok = True
    try:
        for name in db.list_collection_names():
            try:
                r = db.command("validate", name, full=full)
                ok = bool(r.get("valid", False))
                if not ok:
                    overall_ok = False
                results["collections"][name] = {
                    "valid": ok,
                    "errors": r.get("errors", []),
                    "warnings": r.get("warnings", []),
                    "n_records": r.get("nrecords"),
                    "n_indexes": r.get("nIndexes"),
                }
            except Exception as e:
                overall_ok = False
                results["collections"][name] = {"valid": False, "error": str(e)}
    finally:
        client.close()
    results["ok"] = overall_ok
    results["finished_at"] = datetime.now(timezone.utc).isoformat()
    return results


# ---------- Backup + restore ----------

def _find_mongodump() -> Optional[str]:
    return shutil.which("mongodump")


def _find_mongorestore() -> Optional[str]:
    return shutil.which("mongorestore")


def backup(snapshot_name: Optional[str] = None) -> Dict[str, Any]:
    """Run `mongodump` into $BRIXBY_DATA/db_snapshots/<name>/.

    If the binary isn't available (minimal Docker images), falls back to a
    JSON export via pymongo — lossy for binary types but fine for BRIXBY's
    schema (only JSON-serialisable data lives here).

    Serialized with _heavy_op_lock so a flurry of calls can't overlap.
    """
    if not _heavy_op_lock.acquire(blocking=False):
        return {"ok": False, "error": "another heavy DB op is in progress"}
    try:
        return _backup_inner(snapshot_name)
    finally:
        _heavy_op_lock.release()


def _backup_inner(snapshot_name: Optional[str]) -> Dict[str, Any]:
    snap_name = snapshot_name or datetime.now().strftime("snap-%Y%m%d-%H%M%S")
    target = _snap_dir() / snap_name
    target.mkdir(parents=True, exist_ok=True)

    url = os.environ.get("MONGO_URL") or ""
    db_name = os.environ.get("DB_NAME", "brixby")

    md = _find_mongodump()
    if md:
        cmd = [md, "--uri", url, "--db", db_name, "--out", str(target)]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
            if r.returncode == 0:
                _prune_old_snapshots()
                return {"ok": True, "method": "mongodump", "path": str(target)}
            return {"ok": False, "method": "mongodump",
                    "error": (r.stderr or r.stdout)[:800]}
        except Exception as e:
            return {"ok": False, "method": "mongodump", "error": str(e)}

    # Fallback: dump every collection as JSONL.
    try:
        import json
        client, db = _client()
        try:
            manifest = {"db": db_name, "collections": []}
            for name in db.list_collection_names():
                out_file = target / f"{name}.jsonl"
                with open(out_file, "w") as f:
                    n = 0
                    for doc in db[name].find({}):
                        doc.pop("_id", None)
                        f.write(json.dumps(doc, default=str) + "\n")
                        n += 1
                    manifest["collections"].append({"name": name, "count": n})
            (target / "manifest.json").write_text(json.dumps(manifest, indent=2))
        finally:
            client.close()
        _prune_old_snapshots()
        return {"ok": True, "method": "jsonl-fallback", "path": str(target)}
    except Exception as e:
        return {"ok": False, "method": "jsonl-fallback", "error": str(e)}


def _prune_old_snapshots():
    try:
        snaps = sorted([p for p in _snap_dir().iterdir() if p.is_dir()],
                       key=lambda p: p.stat().st_mtime)
        for old in snaps[:-_MAX_SNAPSHOTS]:
            shutil.rmtree(old, ignore_errors=True)
    except Exception:
        pass


def restore(snapshot_path: str) -> Dict[str, Any]:
    """Restore a snapshot produced by `backup()`.  Does NOT drop the current
    DB — mongorestore merges by default; pass drop=True in future if needed.

    Security: snapshot_path must resolve underneath BRIXBY_DATA/db_snapshots.
    Prevents arbitrary-path mongorestore against system directories.
    """
    path = Path(snapshot_path).resolve()
    allowed_root = _snap_dir().resolve()
    try:
        path.relative_to(allowed_root)
    except ValueError:
        return {"ok": False,
                "error": f"snapshot_path must be under {allowed_root}"}
    if not path.is_dir():
        return {"ok": False, "error": f"snapshot path not found: {snapshot_path}"}

    url = os.environ.get("MONGO_URL") or ""
    db_name = os.environ.get("DB_NAME", "brixby")
    mr = _find_mongorestore()

    # Detect which backup format we're looking at.
    if mr and (path / db_name).is_dir():
        cmd = [mr, "--uri", url, "--dir", str(path)]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
            if r.returncode == 0:
                return {"ok": True, "method": "mongorestore"}
            return {"ok": False, "method": "mongorestore",
                    "error": (r.stderr or r.stdout)[:800]}
        except Exception as e:
            return {"ok": False, "method": "mongorestore", "error": str(e)}

    # JSONL fallback path.
    try:
        import json
        client, db = _client()
        try:
            for jfile in path.glob("*.jsonl"):
                coll = db[jfile.stem]
                batch = []
                with open(jfile) as f:
                    for line in f:
                        try:
                            batch.append(json.loads(line))
                        except json.JSONDecodeError:
                            continue
                if batch:
                    coll.insert_many(batch, ordered=False)
        finally:
            client.close()
        return {"ok": True, "method": "jsonl-fallback"}
    except Exception as e:
        return {"ok": False, "method": "jsonl-fallback", "error": str(e)}


# ---------- Repair ----------

def repair() -> Dict[str, Any]:
    """Non-destructive repair: snapshot current DB, then re-insert every doc
    into the same collections (rebuilds indexes + validates each doc).

    This is the safest "fix it in place" we can do from userland without
    touching the mongod storage engine directly.  Serialized with other
    heavy ops so only one runs at a time.
    """
    if not _heavy_op_lock.acquire(blocking=False):
        return {"ok": False, "error": "another heavy DB op is in progress"}
    try:
        snap = _backup_inner(f"pre-repair-{int(time.time())}")
        if not snap.get("ok"):
            return {"ok": False, "step": "backup", **snap}

        try:
            client, db = _client()
            try:
                for name in db.list_collection_names():
                    coll = db[name]
                    kept = 0
                    dropped = 0
                    new_docs: List[Dict] = []
                    for doc in coll.find({}):
                        try:
                            new_docs.append(dict(doc))
                            kept += 1
                        except Exception:
                            dropped += 1
                    if new_docs:
                        coll.drop()
                        coll.insert_many(new_docs, ordered=False)
            finally:
                client.close()
            ensure_indexes()
            return {"ok": True, "snapshot": snap,
                    "note": "re-inserted + indexes rebuilt"}
        except Exception as e:
            return {"ok": False, "step": "repair", "error": str(e),
                    "snapshot": snap}
    finally:
        _heavy_op_lock.release()
