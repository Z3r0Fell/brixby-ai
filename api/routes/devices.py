"""Device discovery + control endpoints (capability-gated)."""
import asyncio
from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from auth.guard import require
from core.memory import (
    get_custom_names, get_devices, get_display_name, load, set_custom_name,
)
from services.ha import get_ha
from services.network import allow_device, block_device, scan_network

router = APIRouter()


class DeviceAction(BaseModel):
    device: str


@router.get("/scan")
async def scan(_: str = Depends(require("scan_network"))):
    devices = await asyncio.to_thread(scan_network)
    return {"devices": devices, "count": len(devices)}


@router.get("/")
async def list_devices(_: str = Depends(require("view_devices"))):
    devices = get_devices()
    custom_names = get_custom_names()
    for dev in devices:
        dev["display_name"] = get_display_name(dev)
        dev["has_custom_name"] = (
            dev.get("ip") in custom_names or dev.get("mac") in custom_names
        )
    return {
        "devices": devices,
        "blocked": load().get("blocked_devices", []),
        "custom_names": custom_names,
    }


@router.post("/block")
async def block(d: DeviceAction, _: str = Depends(require("block_devices"))):
    success = await block_device(d.device)
    return {"ok": success, "blocked": d.device}


@router.post("/allow")
async def allow(d: DeviceAction, _: str = Depends(require("allow_devices"))):
    success = await allow_device(d.device)
    return {"ok": success, "allowed": d.device}


class RenameRequest(BaseModel):
    identifier: str
    new_name: str


@router.post("/rename")
async def rename_device(req: RenameRequest, _: str = Depends(require("rename_devices"))):
    name = (req.new_name or "").strip()
    if not name:
        from fastapi import HTTPException
        raise HTTPException(400, "new_name required")
    set_custom_name(req.identifier, name)
    return {"ok": True, "identifier": req.identifier, "new_name": name}


@router.get("/ha/entities")
async def ha_entities(domain: Optional[str] = None,
                      _: str = Depends(require("view_ha"))):
    ha = get_ha()
    if not await ha.is_healthy():
        return {
            "error": "Home Assistant not connected. Save ha_url + ha_token in Settings.",
            "entities": [],
            "count": 0,
        }
    entities = await ha.get_entities(domain)
    return {"entities": entities, "count": len(entities)}


@router.post("/ha/control")
async def ha_control(data: dict, _: str = Depends(require("control_ha"))):
    ha = get_ha()
    entity_id = data.get("entity_id")
    action = data.get("action", "toggle")
    if not entity_id:
        return {"ok": False, "error": "entity_id required"}
    if action == "on":
        success = await ha.turn_on(entity_id)
    elif action == "off":
        success = await ha.turn_off(entity_id)
    else:
        success = await ha.toggle(entity_id)
    return {"ok": success, "entity_id": entity_id, "action": action}


# ---------- HA device mapping (Eero-via-HA, UniFi-via-HA, any switch/script) ----------

from fastapi import HTTPException as _HTTPException


class HaMapRequest(BaseModel):
    identifier: str            # Device IP or MAC (what appears in /api/devices/)
    entity_id: str             # e.g. "switch.eero_kitchen_pause"
    block_action: str          # "switch.turn_off" | "script.turn_on" | "automation.trigger"
    allow_action: str          # "switch.turn_on"  | "script.turn_on" | "automation.trigger"


@router.get("/ha-map")
async def get_ha_map(_: str = Depends(require("view_devices"))):
    return {"map": load().get("ha_device_map", {}) or {}}


@router.post("/ha-map")
async def set_ha_map(req: HaMapRequest,
                     _: str = Depends(require("configure_integrations"))):
    if not req.identifier.strip():
        raise _HTTPException(400, "identifier required")
    for field in ("block_action", "allow_action"):
        val = getattr(req, field)
        if "." not in val:
            raise _HTTPException(400, f"{field} must be 'domain.service' (e.g. switch.turn_off)")

    def _set(s):
        m = s.setdefault("ha_device_map", {})
        m[req.identifier] = {
            "entity_id": req.entity_id,
            "block_action": req.block_action,
            "allow_action": req.allow_action,
        }
    from core.memory import mutate as _mutate
    _mutate(_set)
    return {"ok": True, "identifier": req.identifier}


@router.delete("/ha-map/{identifier}")
async def delete_ha_map(identifier: str,
                        _: str = Depends(require("configure_integrations"))):
    def _del(s):
        m = s.setdefault("ha_device_map", {})
        m.pop(identifier, None)
    from core.memory import mutate as _mutate
    _mutate(_del)
    return {"ok": True}
