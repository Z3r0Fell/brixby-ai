"""MongoDB-backed state store for BRIXBY.

This is a drop-in replacement for the JSON `core/memory.py` — same sync API
(`load`, `save`, `mutate`, `add_event`, `get_devices`, `add_device`,
`get_custom_names`, `set_custom_name`, `get_display_name`, `ensure_data_dir`)
so nothing else in the codebase needs to change.

Design:
- One document in `state` collection holds all settings + lists
  (admin_token, mod_token, ollama_*, ha_*, tg_*, eero_*, voice_*, devices,
  blocked_devices, custom_names, profiles, rules, chat_history, metadata).
  _id is always the literal string "singleton" so concurrent writers
  upsert-merge instead of racing to create duplicates.
- Events stream goes to a capped-ish `events` collection (keep last 2000,
  trimmed on insert) so the state doc stays small.
- Threading.RLock wraps read-modify-write sequences — Mongo's per-op
  atomicity isn't enough when we need "read the list, append one, save".

If MONGO_URL is missing or the server is unreachable at import time, we
fall back to the legacy JSON store so local deploys without Mongo still
work.  A warning is logged once.
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.config import settings

_lock = threading.RLock()
_STATE_ID = "singleton"
_EVENTS_KEEP = 2000
_CHAT_KEEP = 120

# ---------- Connection ----------

_client = None
_db = None
_fallback_to_json = False
_connection_error = ""


def _connect():
    """Lazy connect to Mongo.  On failure, flag fallback to JSON."""
    global _client, _db, _fallback_to_json, _connection_error
    if _client is not None or _fallback_to_json:
        return

    url = os.environ.get("MONGO_URL")
    db_name = os.environ.get("DB_NAME", "brixby")
    if not url:
        _fallback_to_json = True
        _connection_error = "MONGO_URL not set"
        print(f"⚠️  BRIXBY store: {_connection_error} — using JSON fallback at {settings.memory_file}")
        return

    try:
        from pymongo import MongoClient
        client = MongoClient(url, serverSelectionTimeoutMS=2000)
        client.admin.command("ping")  # Force handshake; raises if unreachable.
        _client = client
        _db = client[db_name]
        _db.state.create_index("_id")
        _db.events.create_index([("t", -1)])
        print(f"✅ BRIXBY store: MongoDB at {url} db={db_name}")
    except Exception as e:
        _fallback_to_json = True
        _connection_error = str(e)
        print(f"⚠️  BRIXBY store: Mongo unreachable ({e}) — using JSON fallback")


def store_status() -> Dict[str, Any]:
    _connect()
    return {
        "backend": "json" if _fallback_to_json else "mongodb",
        "mongo_url": os.environ.get("MONGO_URL") if not _fallback_to_json else None,
        "db_name": os.environ.get("DB_NAME", "brixby") if not _fallback_to_json else None,
        "fallback_reason": _connection_error if _fallback_to_json else None,
        "memory_file": str(settings.memory_file),
    }


# ---------- Default state ----------

def _default_profiles() -> Dict[str, Dict]:
    """Capability-based profile defaults.

    `manage_profiles` is admin-only and cannot be granted to mod/limited
    regardless of what the capability toggles say — enforced in auth.py.
    """
    # Full capability matrix — every BRIXBY action a user can take.
    caps = [
        "view_devices", "scan_network", "block_devices", "allow_devices",
        "rename_devices", "view_ha", "control_ha", "chat", "use_voice",
        "view_logs", "configure_integrations", "backup_restore",
        "shutdown_services", "manage_profiles",
    ]
    return {
        "admin": {
            "name": "Admin", "role": "admin", "has_login": True,
            "capabilities": {c: True for c in caps},
        },
        "mod": {
            "name": "Moderator", "role": "mod", "has_login": True,
            "capabilities": {
                "view_devices": True, "scan_network": True,
                "block_devices": True, "allow_devices": True,
                "rename_devices": True, "view_ha": True, "control_ha": True,
                "chat": True, "use_voice": True, "view_logs": True,
                "configure_integrations": False, "backup_restore": False,
                "shutdown_services": False, "manage_profiles": False,
            },
        },
        "limited": {
            "name": "Limited", "role": "limited", "has_login": False,
            "capabilities": {
                "view_devices": True, "scan_network": False,
                "block_devices": False, "allow_devices": False,
                "rename_devices": False, "view_ha": True, "control_ha": False,
                "chat": True, "use_voice": True, "view_logs": False,
                "configure_integrations": False, "backup_restore": False,
                "shutdown_services": False, "manage_profiles": False,
            },
        },
    }


def _default_state() -> Dict[str, Any]:
    from core.version import VERSION
    return {
        "_id": _STATE_ID,
        "version": VERSION,
        "admin_token": None,
        "mod_token": None,
        "ha_webhook_token": None,
        "telegram_webhook_token": None,
        "devices": [],
        "blocked_devices": [],
        "custom_names": {},
        "ha_device_map": {},
        "dashboard_extensions": [],  # AI-added cards, buttons, or HTML blocks.
        "ha_known_entities": [],     # Snapshot — used to detect new HA entities.
        "chat_history": [],
        "rules": [],
        "pending_approvals": [],
        "profiles": _default_profiles(),
        "ollama_url": settings.ollama_host,
        "ollama_model": settings.ollama_model,
        "voice": {
            "engine": "pyttsx3",
            "voice_id": None,
            "rate": 175,
            "volume": 0.9,
        },
        "stt": {
            "engine": "vosk",
            "wake_word": "brixby",
            "model_id": None,
        },
        "agent": {
            "shell_enabled": True,          # Master switch for shell-command tasks.
            "shell_allowlist": [            # First token must match one of these.
                "pacman", "apt", "apt-get", "yum", "dnf", "zypper",
                "systemctl", "service", "docker",
            ],
            "shell_denylist": ["rm", "mkfs", "dd", "shutdown", "reboot", "kill", "killall"],
            "default_task_ttl_hours": 24,   # How long a pending task waits for approval.
        },
        "eero_configured": False,
        # DeepCamera / camera management
        "cameras": [],
        "camera_detections": [],
        "deepcamera": {
            "enabled": False,
            "skill_path": "",       # Absolute path to DeepCamera repo clone.
            "device": "auto",       # auto | cpu | cuda | mps | rocm
            "model_size": "nano",   # nano | small | medium | large
            "scan_interval_s": 5,
        },
        "created_at": time.time(),
    }


# ---------- Data dir (kept for backward-compat; only used by JSON fallback) ----------

def ensure_data_dir():
    p = settings.data_dir
    p.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(p, 0o700)
    except OSError:
        pass


# ---------- JSON fallback (carbon-copied from memory.py) ----------

def _json_load() -> Dict[str, Any]:
    import json
    ensure_data_dir()
    if not settings.memory_file.exists():
        default = _default_state()
        _json_save(default)
        return default
    try:
        with open(settings.memory_file, "r") as f:
            data = json.load(f)
            # Merge missing defaults in case schema grew (profiles, voice, stt, etc.)
            merged = _default_state()
            merged.update(data)
            # Ensure nested dicts merge too for keys that must be dicts.
            for key in ("profiles", "voice", "stt"):
                if key not in data or not isinstance(data.get(key), dict):
                    merged[key] = _default_state()[key]
            return merged
    except Exception as e:
        print(f"JSON load error: {e} — using empty state")
        return _default_state()


def _json_save(data: Dict[str, Any]):
    import json
    ensure_data_dir()
    tmp = settings.memory_file.with_suffix(".tmp")
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2, default=str)
    tmp.replace(settings.memory_file)
    try:
        os.chmod(settings.memory_file, 0o600)
    except OSError:
        pass


# ---------- Public API (sync, matches memory.py) ----------

def load() -> Dict[str, Any]:
    with _lock:
        _connect()
        if _fallback_to_json:
            return _json_load()
        doc = _db.state.find_one({"_id": _STATE_ID})
        if not doc:
            doc = _default_state()
            _db.state.insert_one(doc)
            return doc
        # Forward-migrate: merge any missing default keys so new fields
        # added after the doc was first written are visible.
        defaults = _default_state()
        dirty = False
        for k, v in defaults.items():
            if k not in doc:
                doc[k] = v
                dirty = True
        # Merge profile schema forward so new capabilities appear on old docs.
        for pname, pdef in defaults["profiles"].items():
            if pname not in doc.get("profiles", {}):
                doc.setdefault("profiles", {})[pname] = pdef
                dirty = True
            else:
                caps = doc["profiles"][pname].setdefault("capabilities", {})
                for c, cv in pdef["capabilities"].items():
                    if c not in caps:
                        caps[c] = cv
                        dirty = True
        if dirty:
            _db.state.replace_one({"_id": _STATE_ID}, doc, upsert=True)
        return doc


def save(data: Dict[str, Any]):
    with _lock:
        _connect()
        data = dict(data)
        data["_id"] = _STATE_ID
        if _fallback_to_json:
            _json_save(data)
            return
        _db.state.replace_one({"_id": _STATE_ID}, data, upsert=True)


def mutate(fn):
    """Run fn(state) under the store lock, then persist."""
    with _lock:
        state = load()
        fn(state)
        save(state)


# ---------- Events ----------

def add_event(event: str, details: Optional[Dict] = None):
    _connect()
    doc = {"t": time.time(), "event": event, "details": details or {}}
    if _fallback_to_json:
        def _add(s):
            s.setdefault("events", []).append(doc)
            if len(s["events"]) > _EVENTS_KEEP:
                s["events"] = s["events"][-_EVENTS_KEEP:]
        mutate(_add)
    else:
        _db.events.insert_one(doc)
        count = _db.events.estimated_document_count()
        if count > _EVENTS_KEEP * 1.2:
            cutoff = list(
                _db.events.find({}, {"_id": 1}).sort("t", 1).limit(count - _EVENTS_KEEP)
            )
            if cutoff:
                _db.events.delete_many({"_id": {"$in": [c["_id"] for c in cutoff]}})
    # Update habit counters for pattern learning.
    try:
        from core.habits import record_event as _re
        _re(event, details)
    except Exception:
        pass
    # Push a lightweight projection to HA sensors in the background.
    try:
        from services.ha import schedule_sensor_sync
        schedule_sensor_sync(reason=event)
    except Exception:
        pass
    # Fire the rules engine — if any rules match this event, they queue/execute.
    try:
        from services.ha import _sync_loop  # reuse the registered loop
        if _sync_loop is not None and not _sync_loop.is_closed():
            from core.rules import evaluate_event
            import asyncio as _a
            _a.run_coroutine_threadsafe(
                evaluate_event(event, details or {}), _sync_loop
            )
    except Exception as e:
        # Never let rule evaluation break the event write.
        print(f"rules evaluate error: {e}")


def get_events(limit: int = 100) -> List[Dict]:
    _connect()
    if _fallback_to_json:
        evts = _json_load().get("events", [])
        return evts[-limit:][::-1]
    return list(
        _db.events.find({}, {"_id": 0}).sort("t", -1).limit(limit)
    )


# ---------- Devices helpers (unchanged interface) ----------

def get_devices() -> List[Dict]:
    return load().get("devices", [])


def add_device(device: Dict) -> bool:
    added = [False]

    def _add(s):
        existing = {dev.get("ip") or dev.get("mac") for dev in s.get("devices", [])}
        key = device.get("ip") or device.get("mac")
        if key and key not in existing:
            s.setdefault("devices", []).append(device)
            added[0] = True
    mutate(_add)
    return added[0]


def get_custom_names() -> Dict[str, str]:
    return load().get("custom_names", {}) or {}


def set_custom_name(identifier: str, new_name: str):
    def _set(s):
        s.setdefault("custom_names", {})[identifier] = new_name.strip()
    mutate(_set)


def get_display_name(device: Dict) -> str:
    custom = get_custom_names()
    ip = device.get("ip", "")
    mac = device.get("mac", "")
    if ip in custom:
        return custom[ip]
    if mac in custom:
        return custom[mac]
    return device.get("name") or device.get("hostname") or ip or "Unknown Device"


# ---------- Chat history helper ----------

def append_chat(role: str, content: str):
    def _add(s):
        hist = s.setdefault("chat_history", [])
        hist.append({"role": role, "content": content, "t": time.time()})
        if len(hist) > _CHAT_KEEP:
            s["chat_history"] = hist[-_CHAT_KEEP:]
    mutate(_add)
