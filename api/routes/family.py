"""REST API for family member management.

Endpoints:
    GET  /api/family/members          — list all family members
    POST /api/family/members          — create a new member
    GET  /api/family/members/{id}     — get one member
    PUT  /api/family/members/{id}     — update a member
    DELETE /api/family/members/{id}   — delete a member
    POST /api/family/members/{id}/note  — add a wellness note
    GET  /api/family/wellness         — wellness summary for all members
    POST /api/family/sos              — trigger SOS for a named member
    GET  /api/family/pending-devices  — list pending device approvals
    POST /api/family/pending-devices/{id}/decide — allow/block/investigate
    GET  /api/family/pending-approvals — list pending rule approval requests
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth.guard import require
from core.family import (
    add_wellness_note, delete_member, get_member, list_members,
    save_member, update_wellness_status, _default_member,
)
from core.memory import load

router = APIRouter()


# ---------- Schemas ----------

class MemberCreate(BaseModel):
    name: str
    relationship: str
    medical_conditions: List[str] = []
    medications: List[str] = []
    allergies: List[str] = []
    doctor_name: str = ""
    doctor_phone: str = ""
    emergency_contacts: List[Dict[str, str]] = []
    devices: List[str] = []
    ha_person_entity: str = ""
    ha_presence_entity: str = ""
    ha_motion_entities: List[str] = []
    notify_on_absence: bool = True
    absence_threshold_minutes: int = 120
    check_in_interval_hours: int = 4


class MemberUpdate(BaseModel):
    name: Optional[str] = None
    relationship: Optional[str] = None
    medical_conditions: Optional[List[str]] = None
    medications: Optional[List[str]] = None
    allergies: Optional[List[str]] = None
    doctor_name: Optional[str] = None
    doctor_phone: Optional[str] = None
    emergency_contacts: Optional[List[Dict[str, str]]] = None
    devices: Optional[List[str]] = None
    ha_person_entity: Optional[str] = None
    ha_presence_entity: Optional[str] = None
    ha_motion_entities: Optional[List[str]] = None
    notify_on_absence: Optional[bool] = None
    absence_threshold_minutes: Optional[int] = None
    check_in_interval_hours: Optional[int] = None
    wellness_status: Optional[str] = None


class NoteBody(BaseModel):
    note: str
    source: str = "admin"


class SOSBody(BaseModel):
    member_name: Optional[str] = None
    location_hint: str = ""


class DeviceDecision(BaseModel):
    decision: str  # allow | block | investigate


# ---------- Member CRUD ----------

@router.get("/members")
async def list_family(profile: str = Depends(require("view_devices"))):
    return {"members": list_members()}


@router.post("/members")
async def create_member(body: MemberCreate, profile: str = Depends(require("manage_profiles"))):
    member = _default_member(body.name, body.relationship)
    for field, value in body.model_dump().items():
        if field in member:
            member[field] = value
    save_member(member)
    return {"ok": True, "member": member}


@router.get("/members/{member_id}")
async def get_one_member(member_id: str, profile: str = Depends(require("view_devices"))):
    m = get_member(member_id)
    if not m:
        raise HTTPException(404, "Member not found")
    return {"member": m}


@router.put("/members/{member_id}")
async def update_member(member_id: str, body: MemberUpdate,
                        profile: str = Depends(require("manage_profiles"))):
    m = get_member(member_id)
    if not m:
        raise HTTPException(404, "Member not found")
    for field, value in body.model_dump(exclude_none=True).items():
        m[field] = value
    save_member(m)
    return {"ok": True, "member": m}


@router.delete("/members/{member_id}")
async def remove_member(member_id: str, profile: str = Depends(require("manage_profiles"))):
    ok = delete_member(member_id)
    return {"ok": ok}


@router.post("/members/{member_id}/note")
async def add_note(member_id: str, body: NoteBody,
                   profile: str = Depends(require("view_devices"))):
    ok = add_wellness_note(member_id, body.note, body.source)
    if not ok:
        raise HTTPException(404, "Member not found")
    return {"ok": True}


# ---------- Wellness ----------

@router.get("/wellness")
async def wellness_summary(profile: str = Depends(require("view_devices"))):
    import time
    members = list_members()
    summary = []
    for m in members:
        last_seen = m.get("last_seen_ts") or 0
        mins_ago = int((time.time() - last_seen) / 60) if last_seen else None
        summary.append({
            "id": m["id"],
            "name": m.get("name"),
            "relationship": m.get("relationship"),
            "wellness_status": m.get("wellness_status", "unknown"),
            "last_seen_minutes_ago": mins_ago,
            "last_check_in_ts": m.get("last_check_in_ts"),
            "recent_notes": (m.get("wellness_notes") or [])[-5:],
        })
    return {"wellness": summary}


# ---------- SOS ----------

@router.post("/sos")
async def trigger_sos(body: SOSBody, profile: str = Depends(require("chat"))):
    from core.guardian import handle_sos
    await handle_sos(body.member_name, body.location_hint)
    return {"ok": True, "message": "Emergency alert dispatched"}


# ---------- Pending device approvals ----------

@router.get("/pending-devices")
async def pending_devices(profile: str = Depends(require("view_devices"))):
    import time
    pending = load().get("pending_device_approvals") or []
    active = [p for p in pending if p.get("decision") is None
              and time.time() <= p.get("expires_at", 0)]
    return {"pending": active}


@router.post("/pending-devices/{approval_id}/decide")
async def decide_device(approval_id: str, body: DeviceDecision,
                        profile: str = Depends(require("block_devices"))):
    from core.guardian import resolve_device_approval
    result = await resolve_device_approval(approval_id, body.decision)
    if not result.get("ok"):
        raise HTTPException(400, result.get("error", "failed"))
    return result


# ---------- Pending rule approvals ----------

@router.get("/pending-approvals")
async def pending_rule_approvals(profile: str = Depends(require("manage_profiles"))):
    """Rule approvals queued by the rules engine (needs_approval=True rules)."""
    import time
    pending = load().get("pending_approvals") or []
    active = [p for p in pending if not p.get("executed")
              and time.time() - p.get("queued_at", 0) < 3600]
    return {"pending": active}


class RuleApprovalDecision(BaseModel):
    approve: bool


@router.post("/pending-approvals/{approval_id}/decide")
async def decide_rule_approval(approval_id: str, body: RuleApprovalDecision,
                                profile: str = Depends(require("manage_profiles"))):
    from core.rules import execute_pending
    result = await execute_pending(approval_id, body.approve)
    if not result.get("ok"):
        raise HTTPException(400, result.get("error", "failed"))
    return result
