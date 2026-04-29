"""HA → BRIXBY webhooks.

Home Assistant authenticates with the `ha_webhook_token` (set on first-run
setup, rotatable from admin).  These endpoints let HA automations drive
BRIXBY without needing a full user login.

Suggested HA configuration.yaml (the dashboard shows this snippet too):

    rest_command:
      brixby_chat:
        url: "http://brixby.local:8000/api/ha/webhook/command"
        method: POST
        headers:
          X-Brixby-Token: !secret brixby_webhook_token
          Content-Type: application/json
        payload: '{"prompt": "{{ prompt }}"}'

      brixby_scan:
        url: "http://brixby.local:8000/api/ha/webhook/scan"
        method: POST
        headers:
          X-Brixby-Token: !secret brixby_webhook_token

      brixby_log_event:
        url: "http://brixby.local:8000/api/ha/webhook/event"
        method: POST
        headers:
          X-Brixby-Token: !secret brixby_webhook_token
          Content-Type: application/json
        payload: '{"event": "{{ event }}", "details": {{ details }} }'
"""
from __future__ import annotations

import asyncio
import hmac
from typing import Any, Dict, Optional

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel

from core.memory import add_event, load
from core.orchestrator import chat
from services.network import scan_network

router = APIRouter()


def _verify(token: Optional[str]):
    """Constant-time compare of the X-Brixby-Token header against ha_webhook_token."""
    mem = load()
    expected = mem.get("ha_webhook_token") or ""
    if not expected:
        raise HTTPException(503, "HA webhooks not configured yet (no webhook token).")
    if not token or not hmac.compare_digest(token, expected):
        raise HTTPException(401, "Invalid or missing X-Brixby-Token header.")


class CommandPayload(BaseModel):
    prompt: str
    profile: str = "limited"  # Default to limited when HA calls in.


@router.post("/webhook/command")
async def ha_command(
    req: CommandPayload,
    x_brixby_token: Optional[str] = Header(None, alias="X-Brixby-Token"),
):
    """HA → BRIXBY natural-language command.

    Default profile is `limited` — HA automations shouldn't be able to block
    devices unless the operator explicitly raises the profile in the payload.
    """
    _verify(x_brixby_token)
    if not req.prompt.strip():
        raise HTTPException(400, "prompt required")
    if req.profile not in ("mod", "limited"):
        raise HTTPException(400, f"Unknown profile: {req.profile} (allowed: mod, limited)")
    result = await chat(req.prompt, profile=req.profile)
    add_event("ha_webhook_command", {"prompt": req.prompt[:80], "profile": req.profile})
    return result


@router.post("/webhook/scan")
async def ha_scan(x_brixby_token: Optional[str] = Header(None, alias="X-Brixby-Token")):
    _verify(x_brixby_token)
    devices = await asyncio.to_thread(scan_network)
    return {"ok": True, "count": len(devices)}


class EventPayload(BaseModel):
    event: str
    details: Optional[Dict[str, Any]] = None


@router.post("/webhook/event")
async def ha_event(
    req: EventPayload,
    x_brixby_token: Optional[str] = Header(None, alias="X-Brixby-Token"),
):
    """HA pushes an event into BRIXBY's log — use for 'motion detected',
    'door opened', etc.  Shows up in the Logs page + feeds autonomy."""
    _verify(x_brixby_token)
    if not req.event.strip():
        raise HTTPException(400, "event name required")
    add_event(f"ha_{req.event}", req.details or {})
    return {"ok": True}
