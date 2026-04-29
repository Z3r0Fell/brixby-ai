"""Admin endpoints: setup, status, profiles, integrations, backup."""
import os
import signal
import subprocess
import time as time_module
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth.guard import (
    ADMIN_ONLY_CAPS, current_profile, generate_token,
    require, resolve_profile, verify_admin,
)
from core.config import settings
from core.memory import get_events, load, mutate, store_status

router = APIRouter()


# ---------- Setup & config ----------

class SetupRequest(BaseModel):
    admin_token: str
    mod_token: Optional[str] = None
    ollama_url: Optional[str] = None
    ollama_model: Optional[str] = None


@router.post("/setup")
async def setup(req: SetupRequest):
    """First-run-only setup.  Once an admin_token exists, returns 409.

    Admin + optional mod token are set here.  If mod_token is omitted one is
    auto-generated and returned in the response so it can be copied.
    A ha_webhook_token is always auto-generated on first setup.
    """
    mem = load()
    if mem.get("admin_token"):
        raise HTTPException(
            409,
            "Already configured. Use POST /api/admin/config (authenticated) to update.",
        )
    if not req.admin_token or len(req.admin_token) < 8:
        raise HTTPException(400, "admin_token must be at least 8 characters")
    if req.mod_token and len(req.mod_token) < 8:
        raise HTTPException(400, "mod_token must be at least 8 characters")
    if req.mod_token and req.mod_token == req.admin_token:
        raise HTTPException(400, "admin_token and mod_token must differ")

    mod_token = req.mod_token or generate_token()
    webhook_token = generate_token()

    def _set(s):
        s["admin_token"] = req.admin_token
        s["mod_token"] = mod_token
        s["ha_webhook_token"] = webhook_token
        if req.ollama_url:
            s["ollama_url"] = req.ollama_url
        if req.ollama_model:
            s["ollama_model"] = req.ollama_model
    mutate(_set)

    from core.ollama import reset_ollama
    reset_ollama()
    return {
        "ok": True,
        "message": "BRIXBY configured",
        "mod_token": mod_token,
        "ha_webhook_token": webhook_token,
    }


class ConfigRequest(BaseModel):
    admin_token: Optional[str] = None
    mod_token: Optional[str] = None
    ollama_url: Optional[str] = None
    ollama_model: Optional[str] = None


@router.post("/config")
async def update_config(req: ConfigRequest, _: str = Depends(verify_admin)):
    """Authenticated config update.  Admin-only.

    Rotating mod_token invalidates any logged-in mod sessions (they'll 401
    on next request and be asked to sign in again with the new token).
    """
    if req.admin_token is not None and len(req.admin_token) < 8:
        raise HTTPException(400, "admin_token must be at least 8 characters")
    if req.mod_token is not None and len(req.mod_token) < 8:
        raise HTTPException(400, "mod_token must be at least 8 characters")

    def _set(s):
        if req.admin_token:
            s["admin_token"] = req.admin_token
        if req.mod_token:
            if req.mod_token == s.get("admin_token"):
                raise HTTPException(400, "admin_token and mod_token must differ")
            s["mod_token"] = req.mod_token
        if req.ollama_url:
            s["ollama_url"] = req.ollama_url
        if req.ollama_model:
            s["ollama_model"] = req.ollama_model
    mutate(_set)

    from core.ollama import reset_ollama
    reset_ollama()
    return {"ok": True}


@router.post("/rotate/mod-token")
async def rotate_mod_token(_: str = Depends(verify_admin)):
    """Generate a fresh mod token and return it exactly once."""
    new_token = generate_token()

    def _set(s):
        s["mod_token"] = new_token
    mutate(_set)
    return {"ok": True, "mod_token": new_token}


@router.post("/rotate/webhook-token")
async def rotate_webhook_token(_: str = Depends(verify_admin)):
    """Generate a fresh HA webhook token and return it exactly once."""
    new_token = generate_token()

    def _set(s):
        s["ha_webhook_token"] = new_token
    mutate(_set)
    return {"ok": True, "ha_webhook_token": new_token}


@router.get("/config/public")
async def public_config():
    """Unauthenticated — tells the dashboard whether setup is needed."""
    from core.version import VERSION
    mem = load()
    return {
        "configured": bool(mem.get("admin_token")),
        "wake_word": settings.wake_word,
        "model": mem.get("ollama_model", settings.ollama_model),
        "version": VERSION,
    }


@router.get("/whoami")
async def whoami(profile: str = Depends(current_profile)):
    """Returns the current caller's profile + capabilities.

    Dashboard uses this after login to decide which Settings cards to show.
    """
    mem = load()
    pdef = mem.get("profiles", {}).get(profile, {})
    return {
        "profile": profile,
        "name": pdef.get("name", profile),
        "role": pdef.get("role", profile),
        "capabilities": pdef.get("capabilities", {}),
    }


@router.get("/models")
async def list_ollama_models(_: str = Depends(current_profile)):
    """List models installed on the Ollama host, for the settings dropdown."""
    from core.ollama import get_ollama
    ollama = get_ollama()
    healthy = await ollama.is_healthy()
    models = await ollama.list_models() if healthy else []
    return {
        "ollama_url": ollama.base,
        "connected": healthy,
        "current_model": ollama.model,
        "models": models,
    }


@router.get("/status")
async def status(_: str = Depends(current_profile)):
    from core.ollama import get_ollama
    from services.ha import get_ha
    from services.tts import status as tts_status
    from services.network import iptables_status
    from core.version import VERSION

    ollama = get_ollama()
    ha = get_ha()
    mem = load()
    return {
        "version": VERSION,
        "ollama_connected": await ollama.is_healthy(),
        "ha_connected": await ha.is_healthy(),
        "model": mem.get("ollama_model", settings.ollama_model),
        "devices_count": len(mem.get("devices", [])),
        "blocked_count": len(mem.get("blocked_devices", [])),
        "events_today": len([
            e for e in get_events(500)
            if e.get("t", 0) > time_module.time() - 86400
        ]),
        "tts": tts_status(),
        "iptables": await iptables_status(),
        "store": store_status(),
    }


@router.get("/events")
async def events_list(limit: int = 100, _: str = Depends(require("view_logs"))):
    """Recent event log (network_scan, block_device, new_device_seen, etc.)."""
    return {"events": get_events(min(limit, 500))}


# ---------- Database health ----------

@router.get("/db/health")
async def db_health(_: str = Depends(current_profile)):
    """Cheap snapshot — safe to poll.  Mongo version, counts, state-doc
    schema check, recent snapshot list.  No collection locks."""
    import asyncio as _a
    from core.db_health import health_snapshot
    return await _a.to_thread(health_snapshot)


@router.post("/db/validate")
async def db_validate(full: bool = False,
                      _: str = Depends(verify_admin)):
    """Run MongoDB's native validate() on every collection.

    `full=false` is fast and non-locking; `full=true` is slow (scans every
    document + index) but definitive."""
    import asyncio as _a
    from core.db_health import validate_collections
    return await _a.to_thread(validate_collections, full)


@router.post("/db/backup")
async def db_backup(_: str = Depends(verify_admin)):
    import asyncio as _a
    from core.db_health import backup as _backup
    return await _a.to_thread(_backup)


class DbRestoreRequest(BaseModel):
    snapshot_path: str


@router.post("/db/restore")
async def db_restore(req: DbRestoreRequest, _: str = Depends(verify_admin)):
    import asyncio as _a
    from core.db_health import restore as _restore
    return await _a.to_thread(_restore, req.snapshot_path)


@router.post("/db/repair")
async def db_repair(_: str = Depends(verify_admin)):
    """Non-destructive repair: take a snapshot, then re-insert every document
    (rebuilds indexes, drops unreadable docs).  Always backs up first."""
    import asyncio as _a
    from core.db_health import repair as _repair
    return await _a.to_thread(_repair)


# ---------- Profiles ----------

class ProfileUpdate(BaseModel):
    profile: str  # "mod" | "limited"  (admin is immutable)
    capabilities: Dict[str, bool]


@router.get("/profiles")
async def get_profiles(_: str = Depends(require("manage_profiles"))):
    mem = load()
    return {"profiles": mem.get("profiles", {})}


@router.post("/profiles")
async def update_profile(req: ProfileUpdate, _: str = Depends(require("manage_profiles"))):
    """Admin-only.  Admin profile is not editable.  Admin-exclusive capabilities
    (manage_profiles, shutdown_services, backup_restore, configure_integrations)
    cannot be enabled for mod/limited."""
    if req.profile == "admin":
        raise HTTPException(400, "Admin profile capabilities are locked on.")
    if req.profile not in ("mod", "limited"):
        raise HTTPException(400, f"Unknown profile: {req.profile}")

    def _set(s):
        profiles = s.setdefault("profiles", {})
        pdef = profiles.get(req.profile)
        if not pdef:
            raise HTTPException(404, f"Profile {req.profile} not found")
        caps = pdef.setdefault("capabilities", {})
        for cap, val in req.capabilities.items():
            if cap in ADMIN_ONLY_CAPS:
                caps[cap] = False  # Always false for non-admin.
            else:
                caps[cap] = bool(val)
    mutate(_set)
    return {"ok": True, "profile": req.profile}


# ---------- Integrations ----------

class HAConfig(BaseModel):
    ha_url: str
    ha_token: str


@router.post("/ha")
async def set_ha(cfg: HAConfig, _: str = Depends(require("configure_integrations"))):
    def _set(s):
        s["ha_url"] = cfg.ha_url.rstrip("/")
        s["ha_token"] = cfg.ha_token
    mutate(_set)

    from services.ha import reset_ha
    reset_ha()
    return {"ok": True, "message": "Home Assistant configured"}


@router.get("/ha/webhook-info")
async def ha_webhook_info(_: str = Depends(require("configure_integrations"))):
    """Returns the current webhook token + ready-to-paste HA config snippet."""
    mem = load()
    token = mem.get("ha_webhook_token") or ""
    return {
        "webhook_token": token,
        "endpoints": {
            "command": "/api/ha/webhook/command",
            "scan": "/api/ha/webhook/scan",
            "event": "/api/ha/webhook/event",
        },
    }


class TelegramConfig(BaseModel):
    token: str
    chat_id: str


@router.post("/telegram")
async def set_telegram(cfg: TelegramConfig, _: str = Depends(require("configure_integrations"))):
    def _set(s):
        s["tg_token"] = cfg.token
        s["tg_chat"] = cfg.chat_id
    mutate(_set)
    return {"ok": True, "message": "Telegram configured"}


class TelegramWebhookRequest(BaseModel):
    base_url: str  # Public URL of this BRIXBY instance (e.g. https://brixby.mydomain.com)


@router.post("/telegram/webhook")
async def telegram_set_webhook(req: TelegramWebhookRequest,
                               _: str = Depends(require("configure_integrations"))):
    """Register this BRIXBY as the Telegram bot's webhook.

    Auto-generates `telegram_webhook_token` if missing (used as a secret
    segment in the webhook URL path), then calls Telegram's setWebhook.
    Returns Telegram's raw response + the full URL registered.
    """
    mem = load()
    if not mem.get("tg_token"):
        raise HTTPException(400, "Set tg_token first (POST /api/admin/telegram).")

    token = mem.get("telegram_webhook_token")
    if not token:
        token = generate_token()

        def _set(s):
            s["telegram_webhook_token"] = token
        mutate(_set)

    from core.telegram import set_webhook
    result = await set_webhook(req.base_url, token)
    return {
        "ok": bool(result.get("ok")),
        "telegram_response": result,
        "webhook_url": f"{req.base_url.rstrip('/')}/api/telegram/webhook/{token}",
        "webhook_token": token,
    }


@router.post("/telegram/test")
async def telegram_test(_: str = Depends(require("configure_integrations"))):
    """Send a test message to the configured chat_id."""
    from core.telegram import send_telegram_message
    ok = await send_telegram_message("🧪 BRIXBY Telegram test — you're connected.")
    return {"ok": ok}


@router.post("/rotate/telegram-webhook-token")
async def rotate_telegram_webhook_token(_: str = Depends(verify_admin)):
    new_token = generate_token()

    def _set(s):
        s["telegram_webhook_token"] = new_token
    mutate(_set)
    return {"ok": True, "telegram_webhook_token": new_token}


class EeroConfig(BaseModel):
    email: str
    base_url: str = "http://10.0.4.1:443"


@router.post("/eero")
async def set_eero(cfg: EeroConfig, _: str = Depends(require("configure_integrations"))):
    def _set(s):
        s["eero_email"] = cfg.email
        s["eero_base"] = cfg.base_url
        s["eero_configured"] = True
    mutate(_set)
    return {"ok": True, "message": "Eero configured (activates when hardware arrives)"}


# ---------- Lifecycle ----------

class ShutdownRequest(BaseModel):
    brixby: bool = True
    ollama: bool = False
    homeassistant: bool = False


@router.post("/shutdown")
async def shutdown_server(body: ShutdownRequest, _: str = Depends(require("shutdown_services"))):
    """Selective graceful stop of BRIXBY, Ollama, and/or Home Assistant.

    Guard: refuses to run when BRIXBY_DEFAULT_ADMIN_TOKEN is set (cloud
    preview / unattended deploys) — would otherwise crash the supervisor.
    """
    if os.environ.get("BRIXBY_DEFAULT_ADMIN_TOKEN"):
        raise HTTPException(
            403,
            "Shutdown disabled in cloud-preview mode. Unset BRIXBY_DEFAULT_ADMIN_TOKEN to enable.",
        )
    stopped = []
    try:
        if body.ollama:
            subprocess.run(["pkill", "-f", "ollama"], check=False, timeout=5)
            stopped.append("ollama")
        if body.homeassistant:
            subprocess.run(["docker", "stop", "homeassistant"], check=False, timeout=10)
            stopped.append("homeassistant")
        if body.brixby:
            stopped.append("brixby")
            os.kill(os.getpid(), signal.SIGTERM)
        return {"ok": True, "stopped": stopped}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ---------- Backup / restore ----------

@router.get("/backup")
async def backup_settings(_: str = Depends(require("backup_restore"))):
    from core.version import VERSION
    mem = load()
    return {
        "version": VERSION,
        "timestamp": time_module.time(),
        "brixby": {
            "admin_token": mem.get("admin_token"),
            "mod_token": mem.get("mod_token"),
            "ha_webhook_token": mem.get("ha_webhook_token"),
            "ollama_model": mem.get("ollama_model"),
            "ollama_url": mem.get("ollama_url"),
            "custom_names": mem.get("custom_names", {}),
            "profiles": mem.get("profiles", {}),
            "rules": mem.get("rules", []),
            "voice": mem.get("voice", {}),
        },
        "home_assistant": {
            "ha_url": mem.get("ha_url"),
            "ha_token": mem.get("ha_token"),
        },
        "telegram": {
            "tg_token": mem.get("tg_token"),
            "tg_chat": mem.get("tg_chat"),
        },
        "eero": {
            "eero_email": mem.get("eero_email"),
            "eero_base": mem.get("eero_base"),
        },
    }


class RestoreRequest(BaseModel):
    backup_data: Dict[str, Any]


@router.post("/restore")
async def restore_settings(req: RestoreRequest, _: str = Depends(require("backup_restore"))):
    data = req.backup_data

    def _restore(s):
        if "brixby" in data:
            b = data["brixby"]
            for k in ("admin_token", "mod_token", "ha_webhook_token",
                     "ollama_model", "ollama_url", "custom_names",
                     "profiles", "rules", "voice"):
                if k in b and b[k] is not None:
                    s[k] = b[k]
        if "home_assistant" in data:
            h = data["home_assistant"]
            if h.get("ha_url"):
                s["ha_url"] = h["ha_url"]
            if h.get("ha_token"):
                s["ha_token"] = h["ha_token"]
        if "telegram" in data:
            t = data["telegram"]
            if t.get("tg_token"):
                s["tg_token"] = t["tg_token"]
            if t.get("tg_chat"):
                s["tg_chat"] = t["tg_chat"]
        if "eero" in data:
            e = data["eero"]
            if e.get("eero_email"):
                s["eero_email"] = e["eero_email"]
            if e.get("eero_base"):
                s["eero_base"] = e["eero_base"]
    mutate(_restore)
    return {"ok": True, "message": "Settings restored successfully"}


# Re-export verify_admin (old path) so other routers that did
# `from api.routes.admin import verify_admin` still work.
__all__ = ["router", "verify_admin"]
