"""BRIXBY v3 FastAPI application."""
import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import RedirectResponse
from starlette.websockets import WebSocketDisconnect

from core.config import settings
from core.memory import load, mutate, ensure_data_dir
from core.ollama import get_ollama
from core.orchestrator import decide_and_act
from core.version import VERSION
from api.routes import admin, ai, devices, voice, ha_webhooks, rules, telegram_webhook, tasks
from api.routes.alexa import router as alexa_router
from api.routes.family import router as family_router
from api.routes.cameras import router as cameras_router
from services.ha import register_loop as register_ha_loop, start_ha_websocket, stop_ha_websocket


# Events the autonomy loop is allowed to auto-react to.  "chat" is explicitly
# excluded — a user rapid-firing prompts must not trigger autonomous blocks.
_AUTONOMY_TRIGGERS = {"new_device_seen"}


def _seed_default_admin_token():
    """If BRIXBY_DEFAULT_ADMIN_TOKEN is set and no admin_token exists yet,
    seed it so the dashboard is usable without running /admin/setup manually.
    This is a dev convenience for the Emergent preview container and any
    unattended first-run scenario.  Production installs should leave the
    env var unset and perform real setup via the dashboard.

    Also seeds a mod token (BRIXBY_DEFAULT_MOD_TOKEN or auto-generated) and
    the HA webhook token on the same first-run pass.
    """
    seed = os.environ.get("BRIXBY_DEFAULT_ADMIN_TOKEN", "").strip()
    if not seed or len(seed) < 8:
        return
    mem = load()
    if mem.get("admin_token"):
        return

    from auth.guard import generate_token
    mod_seed = os.environ.get("BRIXBY_DEFAULT_MOD_TOKEN", "").strip()
    if not mod_seed or len(mod_seed) < 8 or mod_seed == seed:
        mod_seed = generate_token()

    def _set(s):
        s["admin_token"] = seed
        s["mod_token"] = mod_seed
        if not s.get("ha_webhook_token"):
            s["ha_webhook_token"] = generate_token()
    mutate(_set)
    print(f"🔐 Seeded default admin token (len={len(seed)}) + mod token (len={len(mod_seed)})")
    print(f"   Mod token value (dev only): {mod_seed}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    print("🚀 BRIXBY v3 starting...")
    ensure_data_dir()
    _seed_default_admin_token()
    try:
        from core.db_health import ensure_indexes
        await asyncio.to_thread(ensure_indexes)
    except Exception as _e:
        print(f"DB index setup warning: {_e}")
    # Register the event loop so the sync add_event() can schedule HA sensor pushes.
    register_ha_loop(asyncio.get_running_loop())

    ollama = get_ollama()
    if await ollama.is_healthy():
        print("✅ Ollama connected")
        models = await ollama.list_models()
        if ollama.model not in models:
            base = ollama.model.split(":")[0]
            if not any(m.split(":")[0] == base for m in models):
                print(f"⚠️  Model {ollama.model} not found. Run: ollama pull {ollama.model}")
    else:
        print("⚠️  Ollama not running. Start with: ollama serve")

    task = asyncio.create_task(autonomy_loop())
    ha_task = asyncio.create_task(ha_discovery_loop())
    db_task = asyncio.create_task(db_maintenance_loop())
    guardian_task = asyncio.create_task(guardian_loop())
    from services.deepcamera import camera_monitoring_loop
    camera_task = asyncio.create_task(camera_monitoring_loop())
    start_ha_websocket()
    try:
        yield
    finally:
        stop_ha_websocket()
        from services.deepcamera import stop_skill
        stop_skill()
        for t in (task, ha_task, db_task, guardian_task, camera_task):
            t.cancel()
            try:
                await t
            except asyncio.CancelledError:
                pass
        print("👋 BRIXBY shutting down")


app = FastAPI(
    title="BRIXBY v3",
    description="Local Home Network AI Assistant",
    version=VERSION,
    lifespan=lifespan,
)

# CORS — permissive for LAN use.  allow_credentials must stay False when
# allow_origins=["*"] per the CORS spec; we auth via Bearer header anyway.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount dashboard with an absolute path so start directory doesn't matter.
# Served at BOTH /dashboard/ (local convenience) and /api/ui/ (works through
# the Emergent ingress, which routes only /api/* to the backend container).
_DASHBOARD_DIR = Path(__file__).resolve().parent.parent / "dashboard"
if _DASHBOARD_DIR.is_dir():
    app.mount(
        "/dashboard",
        StaticFiles(directory=str(_DASHBOARD_DIR), html=True),
        name="dashboard",
    )
    app.mount(
        "/api/ui",
        StaticFiles(directory=str(_DASHBOARD_DIR), html=True),
        name="dashboard-api",
    )
else:
    print(f"⚠️  Dashboard directory not found at {_DASHBOARD_DIR}")

# Routers — all prefixed with /api so the Emergent ingress routes them to the
# backend.  Locally this means the dashboard talks to /api/admin, /api/ai, etc.
app.include_router(admin.router, prefix="/api/admin", tags=["Admin"])
app.include_router(ai.router, prefix="/api/ai", tags=["AI"])
app.include_router(devices.router, prefix="/api/devices", tags=["Devices"])
app.include_router(voice.router, prefix="/api/voice", tags=["Voice"])
app.include_router(rules.router, prefix="/api/admin/rules", tags=["Rules"])
app.include_router(tasks.router, prefix="/api/tasks", tags=["Tasks"])
app.include_router(ha_webhooks.router, prefix="/api/ha", tags=["HA Webhooks"])
app.include_router(telegram_webhook.router, prefix="/api/telegram", tags=["Telegram Webhook"])
app.include_router(cameras_router, prefix="/api/cameras", tags=["Cameras"])
app.include_router(alexa_router, prefix="/api/alexa", tags=["Alexa"])
app.include_router(family_router, prefix="/api/family", tags=["Family"])


@app.get("/")
async def root():
    return RedirectResponse(url="/dashboard/")


@app.get("/api/health")
async def health():
    ollama = get_ollama()
    healthy = await ollama.is_healthy()
    return {
        "status": "ok",
        "ollama": "connected" if healthy else "disconnected",
        "model": ollama.model,
        "version": VERSION,
    }


async def autonomy_loop():
    """Every 60s, if a security-relevant event has repeated, ask the model
    whether to act.  Chat events never trigger autonomy — see _AUTONOMY_TRIGGERS."""
    while True:
        try:
            await asyncio.sleep(60)
            mem = load()
            events = mem.get("events", [])
            relevant = [
                e.get("event") for e in events[-20:]
                if e.get("event") in _AUTONOMY_TRIGGERS
            ]
            if len(relevant) >= 3 and len(set(relevant[-3:])) == 1:
                await decide_and_act(relevant[-1])
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print(f"Autonomy error: {e}")


async def ha_discovery_loop():
    """Every 15s, poll HA for entities and notice new ones.  For each new
    entity, fire a `ha_entity_added` event so rules can react (and the AI
    can propose a dashboard card).  Only runs when HA is reachable.
    The WebSocket watcher handles real-time state_changed events separately.
    """
    from services.ha import get_ha
    while True:
        try:
            await asyncio.sleep(15)
            ha = get_ha()
            if not await ha.is_healthy():
                continue
            entities = await ha.get_entities()
            if not entities:
                continue
            current_ids = {e.get("entity_id") for e in entities}
            mem = load()
            known = set(mem.get("ha_known_entities") or [])
            new_ids = current_ids - known
            if not known:
                # First successful sync — just seed the known set, don't spam.
                def _seed(s):
                    s["ha_known_entities"] = list(current_ids)
                mutate(_seed)
                continue
            if new_ids:
                for eid in list(new_ids)[:20]:
                    from core.memory import add_event as _ae
                    _ae("ha_entity_added", {"entity_id": eid})
                def _update(s):
                    s["ha_known_entities"] = list(current_ids)
                mutate(_update)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print(f"HA discovery loop error: {e}")


async def guardian_loop():
    """Every 2 minutes: check family wellness, motion inactivity, device TTLs,
    scheduled check-ins, and proactive habit suggestions."""
    from core.guardian import (
        check_family_wellness, check_motion_inactivity,
        expire_device_approvals, run_scheduled_checkins,
    )
    from core.habits import generate_proactive_suggestion
    from core.telegram import send_telegram_message

    suggestion_interval = 3600  # Send proactive suggestions at most hourly.
    last_suggestion = 0.0

    await asyncio.sleep(30)  # Brief grace period on startup.
    while True:
        try:
            await check_family_wellness()
            await check_motion_inactivity()
            await expire_device_approvals()
            await run_scheduled_checkins()

            # Proactive AI suggestions from habit deviations.
            now = asyncio.get_running_loop().time()
            if now - last_suggestion >= suggestion_interval:
                suggestion = await generate_proactive_suggestion()
                if suggestion:
                    await send_telegram_message(f"💡 <b>BRIXBY suggestion:</b>\n{suggestion}")
                last_suggestion = now
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print(f"Guardian loop error: {e}")
        await asyncio.sleep(120)  # Run every 2 minutes.


async def db_maintenance_loop():
    """Periodic database integrity maintenance.

    - Every 6h: fast `validate({full: false})` — surfaces corruption cheaply.
    - Every 24h: `mongodump` snapshot (keeps last 3).
    - On corruption: logs event + sends Telegram notification + creates a task.
    """
    from core.db_health import backup, validate_collections

    FAST_EVERY = 6 * 3600
    BACKUP_EVERY = 24 * 3600
    last_validate = 0.0
    last_backup = 0.0
    startup_grace = 300.0  # Give the app 5 min before the first heavy check.
    await asyncio.sleep(startup_grace)

    while True:
        try:
            now_ = asyncio.get_running_loop().time()
            if now_ - last_validate >= FAST_EVERY:
                result = await asyncio.to_thread(validate_collections, False)
                last_validate = now_
                if not result.get("ok"):
                    from core.memory import add_event as _ae
                    _ae("db_integrity_warning", {"summary": {
                        k: v for k, v in result.get("collections", {}).items()
                        if not v.get("valid")
                    }})
                    try:
                        from core.telegram import send_telegram_message
                        await send_telegram_message(
                            "⚠️ BRIXBY DB integrity check failed — see Logs page."
                        )
                    except Exception:
                        pass
                else:
                    from core.memory import add_event as _ae
                    _ae("db_integrity_ok", {"colls": len(result.get("collections", {}))})

            if now_ - last_backup >= BACKUP_EVERY:
                bk = await asyncio.to_thread(backup)
                last_backup = now_
                from core.memory import add_event as _ae
                _ae("db_backup", {"ok": bk.get("ok"), "method": bk.get("method"),
                                  "path": bk.get("path"), "error": bk.get("error")})
            await asyncio.sleep(600)  # Re-check every 10 min.
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print(f"db_maintenance_loop error: {e}")
            await asyncio.sleep(600)


@app.websocket("/api/ws")
async def ws(ws: WebSocket):
    """Simple keepalive ping.  Catches disconnect cleanly — no crash log."""
    await ws.accept()
    try:
        while True:
            await ws.send_text("alive")
            await asyncio.sleep(5)
    except WebSocketDisconnect:
        pass
