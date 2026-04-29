"""Guardian AI — family safety monitoring, emergency response, and network protection.

Runs as a background loop (started from api/main.py).  Responsibilities:

1. WELLNESS MONITORING
   - Tracks whether each family member's devices are online
   - Checks HA presence/person entities if configured
   - Raises an alert when a member is offline longer than their threshold
   - Schedules gentle wellness check-in messages via TTS or Telegram

2. EMERGENCY DETECTION
   - SOS keyword detection in chat (fires immediately)
   - HA motion sensor inactivity (person not moving when they normally would be)
   - Sends rich Telegram alerts with medical context + action buttons

3. NETWORK GUARDIAN
   - Catches new/unknown devices from scan events
   - Sends Telegram approval request: Allow / Block / Investigate
   - Quarantines (rate-limits via iptables) until decision is made
   - Auto-blocks if no decision within configurable TTL

4. PROACTIVE SUGGESTIONS
   - Pulls habit context from core/habits.py
   - Sends gentle Telegram or TTS suggestions when routine deviates
"""
from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any, Dict, List, Optional

from core.memory import add_event, load, mutate
from core.family import (
    emergency_context, get_member, list_members,
    member_for_device, update_last_seen, update_wellness_status,
    add_wellness_note,
)


# ---------- Wellness monitoring ----------

async def check_family_wellness() -> None:
    """Called periodically. Checks each family member's device presence and
    HA entities.  Raises alerts when someone hasn't been seen for too long."""
    from services.ha import get_ha
    from core.telegram import send_emergency_alert
    from services.tts import speak_async

    ha = get_ha()
    ha_ok = await ha.is_healthy()
    mem = load()
    devices = mem.get("devices") or []
    online_ips = {d["ip"] for d in devices if d.get("online")}
    online_macs = {d.get("mac", "").lower() for d in devices if d.get("online")}

    for member in list_members():
        mid = member["id"]
        name = member.get("name", "Someone")

        # Check HA presence entity if configured — fetch states once per member.
        ha_present: Optional[bool] = None
        presence_eid = member.get("ha_presence_entity") or ""
        person_eid = member.get("ha_person_entity") or ""
        if ha_ok and (presence_eid or person_eid):
            try:
                states = await ha.get_entities()
                if presence_eid:
                    ent = next((e for e in states if e.get("entity_id") == presence_eid), None)
                    if ent:
                        ha_present = ent.get("state") in ("on", "home")
                if person_eid and ha_present is None:
                    ent = next((e for e in states if e.get("entity_id") == person_eid), None)
                    if ent:
                        ha_present = ent.get("state") == "home"
            except Exception:
                pass

        # Check device presence.
        member_devices = member.get("devices") or []
        device_online = any(
            dev in online_ips or dev.lower() in online_macs
            for dev in member_devices
        )

        present = ha_present if ha_present is not None else device_online

        if present:
            update_last_seen(mid)
            continue

        # Person appears absent — check if they've been gone too long.
        last_seen = member.get("last_seen_ts") or 0
        if last_seen == 0:
            continue  # Never seen, skip.

        threshold_mins = member.get("absence_threshold_minutes") or 120
        gone_mins = (time.time() - last_seen) / 60

        if gone_mins < threshold_mins:
            continue
        if not member.get("notify_on_absence", True):
            continue

        # Check if we already alerted recently (don't spam).
        last_alerted_key = f"_guardian_absence_alerted_{mid}"
        last_alerted = (load().get(last_alerted_key) or 0)
        if time.time() - last_alerted < 3600:  # Max 1 alert/hour.
            continue

        # Record that we alerted.
        def _mark(s, k=last_alerted_key):
            s[k] = time.time()
        mutate(_mark)

        gone_h = int(gone_mins // 60)
        gone_m = int(gone_mins % 60)
        gone_str = f"{gone_h}h {gone_m}m" if gone_h else f"{gone_m}m"

        alert_body = (
            f"{name} has not been detected at home for <b>{gone_str}</b>.\n\n"
            + emergency_context(member)
        )
        approval_id = f"wellness:{mid}:{uuid.uuid4().hex[:8]}"
        extra_buttons = [
            {"text": "✅ They're OK", "callback_data": f"ack:{approval_id}"},
            {"text": "📞 Call for help", "callback_data": f"call:{approval_id}"},
        ]
        await send_emergency_alert(
            f"⚠️ {name} not detected at home",
            alert_body,
            approval_id=approval_id,
            extra_buttons=extra_buttons,
        )
        add_event("family_absence_alert", {"member_id": mid, "name": name,
                                           "gone_minutes": int(gone_mins)})
        update_wellness_status(mid, "concern")
        add_wellness_note(mid, f"Absence alert sent — gone {gone_str}", "guardian")

        # Speak locally too.
        try:
            speak_async(f"Attention: {name} has not been detected at home for {gone_str}.")
        except Exception:
            pass


# ---------- Motion inactivity (fall detection via HA) ----------

async def check_motion_inactivity() -> None:
    """Detects prolonged inactivity on rooms where a family member should be
    present.  HA motion sensors that were recently active but then go silent
    can indicate a fall or medical event.

    Configured per member via ha_motion_entities.
    Motion inactivity threshold: 30 minutes of expected activity window.
    """
    from services.ha import get_ha
    from core.telegram import send_emergency_alert

    ha = get_ha()
    if not await ha.is_healthy():
        return

    try:
        states = await ha.get_entities()
    except Exception:
        return

    state_map = {e.get("entity_id", ""): e for e in states}
    now = time.time()

    for member in list_members():
        motion_entities = member.get("ha_motion_entities") or []
        if not motion_entities:
            continue
        mid = member["id"]
        name = member.get("name", "Someone")

        for eid in motion_entities:
            ent = state_map.get(eid)
            if not ent:
                continue

            # last_changed is an ISO timestamp from HA.
            last_changed_str = ent.get("last_changed") or ""
            if not last_changed_str:
                continue

            try:
                import datetime as _dt
                lc = _dt.datetime.fromisoformat(last_changed_str.replace("Z", "+00:00"))
                inactive_secs = (
                    _dt.datetime.now(_dt.timezone.utc) - lc
                ).total_seconds()
            except Exception:
                continue

            # Alert if inactive > 30 min during expected waking hours (07:00–22:00).
            import datetime as _dt2
            hour = _dt2.datetime.now().hour
            if hour < 7 or hour > 22:
                continue
            if inactive_secs < 1800:
                continue

            # Dedupe: only alert once per 2 hours per entity.
            alert_key = f"_guardian_motion_alert_{eid}"
            last_alert = load().get(alert_key) or 0
            if now - last_alert < 7200:
                continue

            def _mark_motion(s, k=alert_key):
                s[k] = now
            mutate(_mark_motion)

            inactive_min = int(inactive_secs // 60)
            fn = (ent.get("attributes") or {}).get("friendly_name") or eid
            alert_body = (
                f"No motion detected on <b>{fn}</b> for <b>{inactive_min} minutes</b>.\n"
                f"This may indicate {name} needs assistance.\n\n"
                + emergency_context(member)
            )
            approval_id = f"motion:{mid}:{uuid.uuid4().hex[:8]}"
            extra_buttons = [
                {"text": "✅ All good", "callback_data": f"ack:{approval_id}"},
                {"text": "🚨 Send help", "callback_data": f"call:{approval_id}"},
            ]
            await send_emergency_alert(
                f"🚨 Possible emergency — {name}",
                alert_body,
                approval_id=approval_id,
                extra_buttons=extra_buttons,
            )
            add_event("motion_inactivity_alert", {
                "member_id": mid, "name": name,
                "entity_id": eid, "inactive_minutes": inactive_min,
            })
            update_wellness_status(mid, "concern")
            add_wellness_note(mid, f"Motion inactivity alert on {eid} ({inactive_min}m)", "guardian")


# ---------- SOS detection ----------

async def handle_sos(member_name: Optional[str], location_hint: str = "") -> None:
    """Called when an SOS keyword is detected in chat or voice.
    Sends an immediate emergency alert with full medical context."""
    from core.telegram import send_emergency_alert
    from services.tts import speak_async

    member = None
    if member_name:
        from core.family import get_member_by_name
        member = get_member_by_name(member_name)

    if member:
        body = emergency_context(member)
        name = member.get("name", "Unknown")
        if location_hint:
            body = f"<b>Location:</b> {location_hint}\n\n" + body
        approval_id = f"sos:{member['id']}:{uuid.uuid4().hex[:8]}"
    else:
        body = location_hint or "SOS signal received from the home network."
        name = "Family member"
        approval_id = f"sos:unknown:{uuid.uuid4().hex[:8]}"

    extra_buttons = [
        {"text": "📞 Call 911", "callback_data": f"call911:{approval_id}"},
        {"text": "✅ I'm responding", "callback_data": f"ack:{approval_id}"},
    ]
    await send_emergency_alert(
        f"🚨 SOS — {name} needs help NOW",
        body,
        approval_id=approval_id,
        extra_buttons=extra_buttons,
    )
    add_event("sos_triggered", {"name": name, "location": location_hint})
    try:
        speak_async(f"Emergency alert sent. {name} has triggered SOS.")
    except Exception:
        pass


# ---------- Network guardian (unknown device workflow) ----------

async def handle_unknown_device(device: Dict) -> None:
    """Called when a new/unrecognised device appears on the network.
    Sends a Telegram approval request with device info.
    Auto-blocks after TTL if no decision is made.
    """
    from core.telegram import send_telegram_message

    ip = device.get("ip") or "?"
    mac = device.get("mac") or "unknown"
    name = device.get("name") or ip
    approval_id = f"dev:{uuid.uuid4().hex[:12]}"
    ttl_minutes = (load().get("agent") or {}).get("unknown_device_ttl_minutes", 15)

    # Store the pending device decision.
    def _queue(s):
        pending = s.setdefault("pending_device_approvals", [])
        pending.append({
            "id": approval_id,
            "ip": ip,
            "mac": mac,
            "name": name,
            "created_at": time.time(),
            "expires_at": time.time() + ttl_minutes * 60,
            "decision": None,
        })
        if len(pending) > 50:
            s["pending_device_approvals"] = pending[-50:]
    mutate(_queue)

    text = (
        f"🔍 <b>Unknown device on your network</b>\n\n"
        f"<b>Name:</b> {name}\n"
        f"<b>IP:</b> <code>{ip}</code>\n"
        f"<b>MAC:</b> <code>{mac}</code>\n\n"
        f"Decide within {ttl_minutes} minutes or it will be <b>auto-blocked</b>."
    )
    buttons = [[
        {"text": "✅ Allow", "callback_data": f"allow_dev:{approval_id}"},
        {"text": "🚫 Block", "callback_data": f"block_dev:{approval_id}"},
        {"text": "🔎 Investigate", "callback_data": f"inv_dev:{approval_id}"},
    ]]
    await send_telegram_message(text, buttons)
    add_event("unknown_device_pending", {"ip": ip, "mac": mac, "approval_id": approval_id})


async def expire_device_approvals() -> None:
    """Auto-block devices whose approval TTL has elapsed without a decision."""
    from services.network import block_device

    mem = load()
    pending = mem.get("pending_device_approvals") or []
    now = time.time()
    expired = [p for p in pending if p.get("decision") is None
               and now > p.get("expires_at", 0)]

    for p in expired:
        ip = p.get("ip") or ""
        if ip:
            await block_device(ip)
            add_event("unknown_device_auto_blocked", {"ip": ip, "mac": p.get("mac")})

    if expired:
        def _clean(s):
            s["pending_device_approvals"] = [
                p for p in (s.get("pending_device_approvals") or [])
                if p.get("decision") is not None or time.time() <= p.get("expires_at", 0)
            ]
        mutate(_clean)


async def resolve_device_approval(approval_id: str, decision: str) -> Dict:
    """Called by the Telegram webhook when admin taps Allow/Block/Investigate.
    decision: 'allow' | 'block' | 'investigate'
    """
    from services.network import block_device, allow_device

    mem = load()
    pending = mem.get("pending_device_approvals") or []
    entry = next((p for p in pending if p.get("id") == approval_id), None)
    if not entry:
        return {"ok": False, "error": "not found or expired"}

    ip = entry.get("ip") or ""
    mac = entry.get("mac") or ""

    def _decide(s, d=decision):
        for p in s.get("pending_device_approvals") or []:
            if p.get("id") == approval_id:
                p["decision"] = d
                p["decided_at"] = time.time()
                return
    mutate(_decide)

    if decision == "block" and ip:
        await block_device(ip)
        add_event("unknown_device_blocked", {"ip": ip, "mac": mac, "by": "admin"})
        return {"ok": True, "action": "blocked", "ip": ip}

    if decision == "allow":
        await allow_device(ip or mac)
        # Add to known devices whitelist so it won't trigger again.
        def _whitelist(s):
            known = s.setdefault("known_device_whitelist", [])
            ident = mac or ip
            if ident and ident not in known:
                known.append(ident)
        mutate(_whitelist)
        add_event("unknown_device_allowed", {"ip": ip, "mac": mac, "by": "admin"})
        return {"ok": True, "action": "allowed", "ip": ip}

    add_event("unknown_device_investigate", {"ip": ip, "mac": mac})
    return {"ok": True, "action": "investigating", "ip": ip}


# ---------- Proactive check-in messages ----------

async def send_wellness_checkin(member: Dict) -> None:
    """Send a gentle check-in message via TTS (spoken locally) and optionally
    Telegram.  Used by the scheduled check-in loop."""
    from services.tts import speak_async

    name = member.get("name", "there")
    hour = __import__("datetime").datetime.now().hour

    if 5 <= hour < 12:
        greeting = f"Good morning, {name}. Just checking in — let me know if you need anything."
    elif 12 <= hour < 17:
        greeting = f"Good afternoon, {name}. How are you feeling? I'm here if you need me."
    elif 17 <= hour < 21:
        greeting = f"Good evening, {name}. Hope your day went well. Let me know if you need anything."
    else:
        greeting = f"{name}, it's getting late. Make sure you're comfortable. I'm watching over things."

    try:
        speak_async(greeting)
    except Exception:
        pass

    add_wellness_note(member["id"], f"Scheduled check-in: {greeting[:80]}", "guardian")
    add_event("wellness_checkin", {"member_id": member["id"], "name": name})


async def run_scheduled_checkins() -> None:
    """Check if any family member is due for a check-in."""
    now = time.time()
    for member in list_members():
        interval_secs = member.get("check_in_interval_hours", 4) * 3600
        last = member.get("last_check_in_ts") or 0
        if now - last >= interval_secs:
            await send_wellness_checkin(member)
            def _update(s, mid=member["id"]):
                for m in s.get("family_members") or []:
                    if m.get("id") == mid:
                        m["last_check_in_ts"] = now
            mutate(_update)
