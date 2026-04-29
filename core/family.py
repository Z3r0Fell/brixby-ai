"""Family member management.

Stores profiles for the people BRIXBY protects — separate from BRIXBY's
own admin/mod/limited access profiles.  Each family member has:

  - Name and relationship to the primary admin
  - Medical conditions and medications (so the AI can respond appropriately)
  - Emergency contacts (doctor, neighbour, etc.)
  - Device associations (IPs/MACs that belong to that person)
  - Home Assistant person / presence entities
  - Wellness tracking (last seen, last check-in, notes)

Data lives in state["family_members"] — a list of member dicts.
"""
from __future__ import annotations

import time
import uuid
from typing import Any, Dict, List, Optional

from core.memory import add_event, load, mutate


# ---------- Data model ----------

def _default_member(name: str, relationship: str) -> Dict:
    return {
        "id": str(uuid.uuid4()),
        "name": name,
        "relationship": relationship,          # wife, daughter, parent, …
        "medical_conditions": [],              # ["diabetes", "heart condition"]
        "medications": [],                     # ["metformin 500mg"]
        "allergies": [],
        "doctor_name": "",
        "doctor_phone": "",
        "emergency_contacts": [],              # [{name, phone, role}]
        "devices": [],                         # IPs or MACs that belong to them
        "ha_person_entity": "",               # person.sarah
        "ha_presence_entity": "",             # binary_sensor.sarah_home
        "ha_motion_entities": [],             # binary_sensor.bedroom_motion …
        "notify_on_absence": True,
        "absence_threshold_minutes": 120,     # Alert if offline > this long
        "check_in_interval_hours": 4,
        "wellness_status": "unknown",          # ok | concern | emergency | unknown
        "last_seen_ts": 0.0,
        "last_check_in_ts": 0.0,
        "wellness_notes": [],                  # [{ts, note, source}]
        "created_at": time.time(),
        "updated_at": time.time(),
    }


# ---------- CRUD ----------

def list_members() -> List[Dict]:
    return list(load().get("family_members") or [])


def get_member(member_id: str) -> Optional[Dict]:
    for m in list_members():
        if m.get("id") == member_id:
            return m
    return None


def get_member_by_name(name: str) -> Optional[Dict]:
    nl = name.lower()
    for m in list_members():
        if m.get("name", "").lower() == nl:
            return m
    return None


def save_member(member: Dict) -> Dict:
    """Create or update a family member record."""
    if not member.get("id"):
        member["id"] = str(uuid.uuid4())
    member["updated_at"] = time.time()

    def _upsert(s):
        members = s.setdefault("family_members", [])
        for i, m in enumerate(members):
            if m.get("id") == member["id"]:
                members[i] = member
                return
        members.append(member)
    mutate(_upsert)
    return member


def delete_member(member_id: str) -> bool:
    removed = [False]

    def _del(s):
        members = s.get("family_members") or []
        new = [m for m in members if m.get("id") != member_id]
        removed[0] = len(new) != len(members)
        s["family_members"] = new
    mutate(_del)
    return removed[0]


def add_wellness_note(member_id: str, note: str, source: str = "system") -> bool:
    updated = [False]

    def _note(s):
        for m in s.get("family_members") or []:
            if m.get("id") == member_id:
                notes = m.setdefault("wellness_notes", [])
                notes.append({"ts": time.time(), "note": note, "source": source})
                if len(notes) > 200:
                    m["wellness_notes"] = notes[-200:]
                m["last_check_in_ts"] = time.time()
                updated[0] = True
                return
    mutate(_note)
    return updated[0]


def update_wellness_status(member_id: str, status: str) -> bool:
    """status: ok | concern | emergency | unknown"""
    valid = {"ok", "concern", "emergency", "unknown"}
    if status not in valid:
        return False
    updated = [False]

    def _upd(s):
        for m in s.get("family_members") or []:
            if m.get("id") == member_id:
                m["wellness_status"] = status
                m["updated_at"] = time.time()
                updated[0] = True
                return
    mutate(_upd)
    return updated[0]


def update_last_seen(member_id: str) -> None:
    def _upd(s):
        for m in s.get("family_members") or []:
            if m.get("id") == member_id:
                m["last_seen_ts"] = time.time()
                if m.get("wellness_status") == "concern":
                    m["wellness_status"] = "ok"
                return
    mutate(_upd)


# ---------- Device ownership ----------

def member_for_device(identifier: str) -> Optional[Dict]:
    """Return the family member whose device list contains this IP or MAC."""
    ident_lower = identifier.lower()
    for m in list_members():
        for dev in m.get("devices") or []:
            if dev.lower() == ident_lower:
                return m
    return None


# ---------- AI context summary ----------

def family_context_summary() -> str:
    """Return a compact summary of family members for the LLM system prompt."""
    members = list_members()
    if not members:
        return ""
    lines = []
    for m in members:
        name = m.get("name", "Unknown")
        rel = m.get("relationship", "")
        status = m.get("wellness_status", "unknown")
        conds = ", ".join(m.get("medical_conditions") or []) or "none"
        meds = ", ".join(m.get("medications") or []) or "none"
        last_seen = m.get("last_seen_ts") or 0
        if last_seen:
            mins_ago = int((time.time() - last_seen) / 60)
            seen_str = f"{mins_ago}m ago" if mins_ago < 120 else f"{mins_ago // 60}h ago"
        else:
            seen_str = "unknown"
        lines.append(
            f"{name} ({rel}): status={status}, last_seen={seen_str}, "
            f"conditions=[{conds}], meds=[{meds}]"
        )
    return "Family: " + "; ".join(lines) + "."


def emergency_context(member: Dict) -> str:
    """Return a full emergency brief for the Telegram alert body."""
    lines = [
        f"<b>Family member:</b> {member.get('name')} ({member.get('relationship')})",
    ]
    conds = member.get("medical_conditions") or []
    if conds:
        lines.append(f"<b>Conditions:</b> {', '.join(conds)}")
    meds = member.get("medications") or []
    if meds:
        lines.append(f"<b>Medications:</b> {', '.join(meds)}")
    allergies = member.get("allergies") or []
    if allergies:
        lines.append(f"<b>Allergies:</b> {', '.join(allergies)}")
    if member.get("doctor_name"):
        lines.append(f"<b>Doctor:</b> {member['doctor_name']} — {member.get('doctor_phone','')}")
    contacts = member.get("emergency_contacts") or []
    for c in contacts[:3]:
        lines.append(f"<b>{c.get('role','Contact')}:</b> {c.get('name','')} — {c.get('phone','')}")
    return "\n".join(lines)
