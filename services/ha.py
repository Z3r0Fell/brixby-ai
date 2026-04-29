"""Home Assistant REST client + BRIXBY→HA sensor publisher + WebSocket watcher.

Three directions:

- BRIXBY → HA (REST): `get_states`, `call_service`, `turn_on/off/toggle` and
  `publish_sensor` (creates/updates `sensor.brixby_*` entities in HA so
  HA automations can react to BRIXBY state).

- HA → BRIXBY (REST webhook): lives in `api/routes/ha_webhooks.py`.

- HA → BRIXBY (WebSocket, real-time): `HAWebSocketWatcher` subscribes to
  HA's `state_changed` event stream so BRIXBY sees entity updates instantly
  instead of waiting for the 60-second poll.  Requires `websockets` package.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Dict, List, Optional

import httpx

from core.memory import load

logger = logging.getLogger(__name__)


# Bucket for the background sensor sync so we don't spam HA on every event.
_sync_pending = False
_sync_lock: Optional[asyncio.Lock] = None  # lazy-init inside the event loop
_sync_loop: Optional[asyncio.AbstractEventLoop] = None


class HomeAssistant:
    def __init__(self):
        mem = load()
        self.base = (mem.get("ha_url") or "http://localhost:8123").rstrip("/")
        self.token = mem.get("ha_token", "")
        self.client = httpx.AsyncClient(timeout=15.0)

    def _headers(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    async def is_healthy(self) -> bool:
        if not self.token:
            return False
        try:
            r = await self.client.get(f"{self.base}/api/", headers=self._headers())
            return r.status_code == 200
        except Exception:
            return False

    async def get_states(self) -> List[Dict]:
        if not self.token:
            return []
        try:
            r = await self.client.get(f"{self.base}/api/states", headers=self._headers())
            return r.json() if r.status_code == 200 else []
        except Exception as e:
            print(f"HA states error: {e}")
            return []

    async def get_entities(self, domain: Optional[str] = None) -> List[Dict]:
        states = await self.get_states()
        if domain:
            return [s for s in states if s["entity_id"].startswith(domain + ".")]
        return states

    async def call_service(self, domain: str, service: str,
                           entity_id: Optional[str] = None,
                           data: Optional[Dict] = None) -> bool:
        if not self.token:
            return False
        payload: Dict = {"entity_id": entity_id} if entity_id else {}
        if data:
            payload.update(data)
        try:
            r = await self.client.post(
                f"{self.base}/api/services/{domain}/{service}",
                headers=self._headers(), json=payload,
            )
            return r.status_code in (200, 201)
        except Exception as e:
            print(f"HA service call error: {e}")
            return False

    async def turn_on(self, entity_id: str) -> bool:
        return await self.call_service("homeassistant", "turn_on", entity_id)

    async def turn_off(self, entity_id: str) -> bool:
        return await self.call_service("homeassistant", "turn_off", entity_id)

    async def toggle(self, entity_id: str) -> bool:
        return await self.call_service("homeassistant", "toggle", entity_id)

    async def publish_sensor(self, entity_id: str, state: Any,
                             attributes: Optional[Dict] = None) -> bool:
        """POST /api/states/<entity_id> — creates or updates a pseudo-sensor
        in HA.  HA's REST API lets you write arbitrary entity_ids; typical
        convention is `sensor.brixby_*` or `binary_sensor.brixby_*`.
        """
        if not self.token:
            return False
        payload = {"state": str(state), "attributes": attributes or {}}
        try:
            r = await self.client.post(
                f"{self.base}/api/states/{entity_id}",
                headers=self._headers(), json=payload,
            )
            return r.status_code in (200, 201)
        except Exception as e:
            print(f"HA publish_sensor error: {e}")
            return False

    async def aclose(self):
        try:
            await self.client.aclose()
        except Exception:
            pass


_ha: Optional[HomeAssistant] = None


def get_ha() -> HomeAssistant:
    global _ha
    mem = load()
    current_url = (mem.get("ha_url") or "http://localhost:8123").rstrip("/")
    current_token = mem.get("ha_token", "")
    if _ha is None or _ha.base != current_url or _ha.token != current_token:
        _ha = HomeAssistant()
    return _ha


def reset_ha():
    global _ha
    _ha = None


# ---------- BRIXBY → HA sensor sync ----------

async def _do_sensor_sync(reason: str = ""):
    """Push BRIXBY's current state into HA as sensor entities.  Best-effort;
    silently skips when HA isn't configured or reachable."""
    ha = get_ha()
    if not await ha.is_healthy():
        return
    mem = load()
    devices = mem.get("devices", []) or []
    blocked = mem.get("blocked_devices", []) or []

    # Lightweight idempotent updates — HA coalesces equal states.
    await asyncio.gather(
        ha.publish_sensor(
            "sensor.brixby_devices_count", len(devices),
            {"friendly_name": "BRIXBY Devices Seen", "unit_of_measurement": "devices",
             "icon": "mdi:lan", "source": "BRIXBY"}),
        ha.publish_sensor(
            "sensor.brixby_blocked_count", len(blocked),
            {"friendly_name": "BRIXBY Blocked Devices", "unit_of_measurement": "devices",
             "icon": "mdi:shield-off", "source": "BRIXBY"}),
        ha.publish_sensor(
            "sensor.brixby_last_event", reason[:250] or "idle",
            {"friendly_name": "BRIXBY Last Event", "icon": "mdi:bell-ring",
             "source": "BRIXBY"}),
        ha.publish_sensor(
            "binary_sensor.brixby_new_device",
            "on" if reason == "new_device_seen" else "off",
            {"friendly_name": "BRIXBY New Device Seen", "device_class": "occupancy",
             "source": "BRIXBY"}),
        return_exceptions=True,
    )


def register_loop(loop: asyncio.AbstractEventLoop):
    """Called from api.main lifespan so we can schedule syncs from sync code."""
    global _sync_loop
    _sync_loop = loop


def schedule_sensor_sync(reason: str = ""):
    """Fire-and-forget, thread-safe.  Called from `add_event()` (which is sync).

    No-ops when no event loop is registered (e.g. during unit tests) or when
    HA integration isn't healthy.
    """
    global _sync_pending
    if _sync_loop is None or _sync_loop.is_closed():
        return
    # De-dupe: if a sync is already queued, just update the reason.
    if _sync_pending:
        return
    _sync_pending = True

    async def _runner():
        global _sync_pending, _sync_lock
        if _sync_lock is None:
            _sync_lock = asyncio.Lock()
        try:
            async with _sync_lock:
                await _do_sensor_sync(reason=reason)
        finally:
            _sync_pending = False

    try:
        asyncio.run_coroutine_threadsafe(_runner(), _sync_loop)
    except Exception as e:
        _sync_pending = False
        print(f"schedule_sensor_sync error: {e}")


# ---------- HA WebSocket watcher (real-time state_changed events) ----------

class HAWebSocketWatcher:
    """Persistent WebSocket connection to HA's event bus.

    Subscribes to ``state_changed`` events and fires them into BRIXBY's
    event log so rules, the autonomy loop, and the UI can react in real time
    instead of waiting for the 60-second REST poll.

    Auto-reconnects after any disconnect or error with exponential back-off.
    """

    _RECONNECT_DELAYS = (5, 10, 20, 30, 60)

    def __init__(self):
        self._task: Optional[asyncio.Task] = None
        self._running = False

    def start(self):
        if self._task is None or self._task.done():
            self._running = True
            self._task = asyncio.create_task(self._loop())

    def stop(self):
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()

    async def _loop(self):
        attempt = 0
        while self._running:
            try:
                await self._connect()
                attempt = 0
                # _connect() returned cleanly (stop() called or HA not configured).
                # Brief pause before re-checking whether to reconnect.
                if self._running:
                    await asyncio.sleep(self._RECONNECT_DELAYS[0])
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                delay = self._RECONNECT_DELAYS[min(attempt, len(self._RECONNECT_DELAYS) - 1)]
                logger.warning("HA WebSocket error (%s) — reconnecting in %ds", exc, delay)
                attempt = min(attempt + 1, len(self._RECONNECT_DELAYS) - 1)
                if self._running:
                    await asyncio.sleep(delay)

    async def _connect(self):
        try:
            import websockets
        except ImportError:
            logger.warning(
                "HA WebSocket watcher requires 'websockets' (pip install websockets). "
                "Falling back to REST polling."
            )
            self._running = False
            return

        from core.memory import add_event as _ae

        mem = load()
        ha_url = (mem.get("ha_url") or "").rstrip("/")
        token = mem.get("ha_token", "")
        if not ha_url or not token:
            return  # Not configured — _loop() will back off and retry.

        ws_url = ha_url.replace("https://", "wss://").replace("http://", "ws://") + "/api/websocket"
        logger.info("HA WebSocket connecting to %s", ws_url)

        async with websockets.connect(ws_url, ping_interval=30, ping_timeout=10) as ws:
            # Auth handshake
            hello = json.loads(await ws.recv())
            if hello.get("type") != "auth_required":
                raise RuntimeError(f"Unexpected hello: {hello.get('type')}")
            await ws.send(json.dumps({"type": "auth", "access_token": token}))
            auth_result = json.loads(await ws.recv())
            if auth_result.get("type") != "auth_ok":
                raise RuntimeError(f"HA auth failed: {auth_result.get('message', 'unknown')}")

            # Subscribe to state_changed
            await ws.send(json.dumps({"id": 1, "type": "subscribe_events",
                                      "event_type": "state_changed"}))
            sub = json.loads(await ws.recv())
            if not sub.get("success"):
                raise RuntimeError(f"HA subscription failed: {sub}")

            logger.info("HA WebSocket connected — subscribed to state_changed")
            _ae("ha_websocket_connected", {"url": ws_url})

            # Event loop
            msg_id = 2
            while self._running:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=60.0)
                except asyncio.TimeoutError:
                    # Send a ping to keep the connection alive.
                    await ws.send(json.dumps({"id": msg_id, "type": "ping"}))
                    msg_id += 1
                    continue

                msg = json.loads(raw)
                if msg.get("type") != "event":
                    continue

                data = msg.get("event", {}).get("data", {})
                entity_id = data.get("entity_id", "")
                new_state = (data.get("new_state") or {}).get("state")
                old_state = (data.get("old_state") or {}).get("state")
                if entity_id and new_state != old_state:
                    _ae("ha_state_changed", {
                        "entity_id": entity_id,
                        "old": old_state,
                        "new": new_state,
                    })


_ha_ws_watcher: Optional[HAWebSocketWatcher] = None


def start_ha_websocket():
    """Start the WebSocket watcher (idempotent — safe to call multiple times)."""
    global _ha_ws_watcher
    if _ha_ws_watcher is None:
        _ha_ws_watcher = HAWebSocketWatcher()
    _ha_ws_watcher.start()


def stop_ha_websocket():
    global _ha_ws_watcher
    if _ha_ws_watcher:
        _ha_ws_watcher.stop()
