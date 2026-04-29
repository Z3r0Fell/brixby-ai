"""BRIXBY rules engine — WHEN event + IF conditions + THEN actions.

Rule schema (stored in state.rules as a list of dicts):

    {
      "id": "uuid",
      "name": "Auto-block new devices at night",
      "enabled": true,
      "trigger": {
        "event": "new_device_seen",      # Event name to match
        "filter": {"ip_prefix": "192.168.1."}  # Optional — matches event.details
      },
      "conditions": [                    # ALL must pass (AND-semantics)
        {"type": "time_range", "start": "22:00", "end": "06:00"},
        {"type": "weekday", "days": [0,1,2,3,4]},              # 0=Mon
        {"type": "count", "event": "new_device_seen", "in_last_minutes": 60, "min": 1}
      ],
      "actions": [                       # All fire in order
        {"type": "block",           "target": "${event.ip}"},
        {"type": "announce",        "text": "Blocked new device ${event.ip}"},
        {"type": "telegram_notify", "text": "Auto-blocked ${event.ip}"},
        {"type": "ha_call_service", "domain": "switch", "service": "turn_off",
                                    "entity_id": "switch.eero_kitchen"},
        {"type": "scan"}
      ],
      "needs_approval": false,
      "approval_via": "telegram"
    }

Placeholders in action fields: ${event.<key>} is substituted from the
trigger event's details (and a few top-level event fields).
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import re
import time
import uuid
from typing import Any, Dict, List, Optional

from core.memory import get_events, load, mutate


# ---------- Placeholder substitution ----------

_PLACEHOLDER = re.compile(r"\$\{event\.([a-zA-Z0-9_]+)\}")


def _sub(value: Any, event_payload: Dict) -> Any:
    if isinstance(value, str):
        def repl(m):
            key = m.group(1)
            return str(event_payload.get(key, ""))
        return _PLACEHOLDER.sub(repl, value)
    if isinstance(value, dict):
        return {k: _sub(v, event_payload) for k, v in value.items()}
    if isinstance(value, list):
        return [_sub(x, event_payload) for x in value]
    return value


# ---------- Trigger / condition evaluation ----------

def _match_trigger(rule: Dict, event_name: str, details: Dict) -> bool:
    trg = rule.get("trigger") or {}
    want = trg.get("event") or ""
    if want == "*" or want == "":
        pass
    elif want != event_name:
        return False
    # Filter is a set of key=expected or key_prefix for strings.
    filt = trg.get("filter") or {}
    for k, expected in filt.items():
        if k.endswith("_prefix"):
            real = k[:-len("_prefix")]
            if not str(details.get(real, "")).startswith(str(expected)):
                return False
        elif str(details.get(k, "")) != str(expected):
            return False
    return True


def _check_time_range(cond: Dict) -> bool:
    start = cond.get("start", "00:00")
    end = cond.get("end", "23:59")
    now = dt.datetime.now().time()
    s = dt.datetime.strptime(start, "%H:%M").time()
    e = dt.datetime.strptime(end, "%H:%M").time()
    if s <= e:
        return s <= now <= e
    # Wraps midnight (e.g. 22:00 → 06:00).
    return now >= s or now <= e


def _check_weekday(cond: Dict) -> bool:
    days = cond.get("days") or list(range(7))
    return dt.datetime.now().weekday() in days


def _check_count(cond: Dict) -> bool:
    name = cond.get("event")
    minutes = int(cond.get("in_last_minutes", 60))
    min_count = int(cond.get("min", 1))
    cutoff = time.time() - minutes * 60
    events = get_events(500)
    c = sum(1 for e in events if e.get("event") == name and e.get("t", 0) >= cutoff)
    return c >= min_count


def _conditions_pass(rule: Dict) -> bool:
    for cond in rule.get("conditions") or []:
        t = cond.get("type")
        ok = True
        if t == "time_range":
            ok = _check_time_range(cond)
        elif t == "weekday":
            ok = _check_weekday(cond)
        elif t == "count":
            ok = _check_count(cond)
        elif t == "always":
            ok = True
        else:
            ok = False  # Unknown condition type -> fail safe.
        if not ok:
            return False
    return True


# ---------- Action execution ----------

async def _execute_action(action: Dict) -> Dict:
    """Run a single action.  Returns a status dict for the audit log."""
    from services.network import block_device, allow_device, scan_network
    from services.ha import get_ha
    from services.voice_engines import speak_async
    from core.telegram import send_telegram_message

    t = action.get("type")
    try:
        if t == "block":
            ok = await block_device(action.get("target") or "")
            return {"ok": ok, "type": t, "target": action.get("target")}
        if t == "allow":
            ok = await allow_device(action.get("target") or "")
            return {"ok": ok, "type": t, "target": action.get("target")}
        if t == "scan":
            await asyncio.to_thread(scan_network)
            return {"ok": True, "type": t}
        if t == "announce":
            text = action.get("text") or ""
            speak_async(text)
            return {"ok": True, "type": t, "text": text[:120]}
        if t == "telegram_notify":
            ok = await send_telegram_message(action.get("text") or "")
            return {"ok": ok, "type": t}
        if t == "ha_call_service":
            ha = get_ha()
            ok = await ha.call_service(
                action.get("domain", "homeassistant"),
                action.get("service", "turn_on"),
                entity_id=action.get("entity_id"),
                data=action.get("data"),
            )
            return {"ok": ok, "type": t, "entity_id": action.get("entity_id")}
        if t == "chat":
            from core.orchestrator import chat
            r = await chat(action.get("prompt", ""), profile=action.get("profile", "admin"))
            return {"ok": True, "type": t, "response": r.get("response", "")[:200]}

        if t == "emergency_alert":
            from core.telegram import send_emergency_alert
            from core.family import get_member_by_name, emergency_context
            member_name = action.get("member")
            member = get_member_by_name(member_name) if member_name else None
            body = action.get("body") or ""
            if member:
                body = (body + "\n\n" + emergency_context(member)).strip()
            ok = await send_emergency_alert(
                action.get("title") or "⚠️ BRIXBY Alert",
                body,
                photo_path=action.get("photo_path"),
            )
            return {"ok": ok, "type": t}

        if t == "wellness_check":
            from core.guardian import send_wellness_checkin
            from core.family import get_member_by_name, list_members
            member_name = action.get("member")
            if member_name:
                member = get_member_by_name(member_name)
                if member:
                    await send_wellness_checkin(member)
                    return {"ok": True, "type": t, "member": member_name}
            else:
                for m in list_members():
                    await send_wellness_checkin(m)
                return {"ok": True, "type": t, "member": "all"}
            return {"ok": False, "type": t, "error": "member not found"}

        if t == "take_snapshot":
            # Fetch a camera snapshot from Home Assistant and send via Telegram.
            from services.ha import get_ha
            from core.telegram import send_photo
            ha = get_ha()
            entity_id = action.get("entity_id") or ""
            caption = action.get("caption") or f"Snapshot from {entity_id}"
            if not entity_id:
                return {"ok": False, "type": t, "error": "entity_id required"}
            try:
                snap_url = f"{ha.base}/api/camera_proxy/{entity_id}"
                import httpx
                async with httpx.AsyncClient(timeout=10) as client:
                    r = await client.get(snap_url, headers=ha._headers())
                if r.status_code == 200:
                    import tempfile, os
                    with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as f:
                        f.write(r.content)
                        tmp = f.name
                    ok = await send_photo(caption, photo_path=tmp)
                    os.unlink(tmp)
                    return {"ok": ok, "type": t, "entity_id": entity_id}
                return {"ok": False, "type": t, "error": f"HA camera returned {r.status_code}"}
            except Exception as e:
                return {"ok": False, "type": t, "error": str(e)}

        if t == "update_member_status":
            from core.family import get_member_by_name, update_wellness_status
            member = get_member_by_name(action.get("member") or "")
            if member:
                update_wellness_status(member["id"], action.get("status") or "ok")
                return {"ok": True, "type": t}
            return {"ok": False, "type": t, "error": "member not found"}

        return {"ok": False, "type": t, "error": f"unknown action type {t!r}"}
    except Exception as e:
        return {"ok": False, "type": t, "error": str(e)}


async def _execute_actions(actions: List[Dict]) -> List[Dict]:
    results = []
    for a in actions:
        results.append(await _execute_action(a))
    return results


# ---------- Public entry points ----------

async def evaluate_event(event_name: str, details: Optional[Dict] = None) -> List[Dict]:
    """Called on every add_event().  Finds matching rules and fires them.

    Rules with needs_approval=True queue their actions in pending_approvals
    and send a Telegram approve/deny message instead of executing directly.
    """
    from core.telegram import send_approval_request

    details = details or {}
    event_payload = {"event": event_name, **details}
    mem = load()
    fired = []

    for rule in mem.get("rules") or []:
        if not rule.get("enabled", True):
            continue
        if not _match_trigger(rule, event_name, details):
            continue
        if not _conditions_pass(rule):
            fired.append({"rule_id": rule.get("id"), "skipped": "conditions"})
            continue

        # Substitute placeholders in the actions.
        resolved = [_sub(a, event_payload) for a in rule.get("actions") or []]

        if rule.get("needs_approval"):
            approval_id = str(uuid.uuid4())
            request = {
                "id": approval_id,
                "rule_id": rule.get("id"),
                "rule_name": rule.get("name", ""),
                "event": event_name,
                "details": details,
                "actions": resolved,
                "created_at": time.time(),
                "expires_at": time.time() + 600,  # 10-min TTL.
            }

            def _enqueue(s, r=request):
                pa = s.setdefault("pending_approvals", [])
                pa.append(r)
                if len(pa) > 20:
                    s["pending_approvals"] = pa[-20:]
            mutate(_enqueue)

            sent = await send_approval_request(
                rule.get("name", "rule"), approval_id, resolved,
            )
            fired.append({"rule_id": rule.get("id"), "queued": approval_id, "telegram_sent": sent})
            continue

        results = await _execute_actions(resolved)
        fired.append({"rule_id": rule.get("id"), "executed": results})

    return fired


async def execute_pending(approval_id: str, approve: bool) -> Dict:
    """Called by the Telegram webhook when the user hits Yes/No."""
    mem = load()
    req = next((r for r in mem.get("pending_approvals") or []
                if r.get("id") == approval_id), None)
    if not req:
        return {"ok": False, "error": "approval_id not found or expired"}
    if time.time() > req.get("expires_at", 0):
        _remove_approval(approval_id)
        return {"ok": False, "error": "expired"}

    _remove_approval(approval_id)
    if not approve:
        return {"ok": True, "action": "denied", "rule_name": req.get("rule_name")}

    results = await _execute_actions(req.get("actions") or [])
    return {"ok": True, "action": "approved", "rule_name": req.get("rule_name"),
            "results": results}


def _remove_approval(approval_id: str):
    def _del(s):
        s["pending_approvals"] = [
            r for r in (s.get("pending_approvals") or [])
            if r.get("id") != approval_id
        ]
    mutate(_del)


# ---------- CRUD ----------

def list_rules() -> List[Dict]:
    return list(load().get("rules") or [])


def save_rule(rule: Dict) -> Dict:
    """Create or update.  Generates id if missing."""
    if "id" not in rule or not rule["id"]:
        rule["id"] = str(uuid.uuid4())
    rule.setdefault("enabled", True)
    rule.setdefault("conditions", [])
    rule.setdefault("actions", [])
    rule.setdefault("needs_approval", False)
    rule.setdefault("approval_via", "telegram")

    def _save(s):
        rules = s.setdefault("rules", [])
        for i, r in enumerate(rules):
            if r.get("id") == rule["id"]:
                rules[i] = rule
                return
        rules.append(rule)
    mutate(_save)
    return rule


def delete_rule(rule_id: str) -> bool:
    removed = [False]

    def _del(s):
        rules = s.setdefault("rules", [])
        new = [r for r in rules if r.get("id") != rule_id]
        removed[0] = len(new) != len(rules)
        s["rules"] = new
    mutate(_del)
    return removed[0]


async def test_rule(rule: Dict, fake_event_name: str, fake_details: Dict) -> Dict:
    """Dry-run a rule: reports trigger match + condition pass + actions that
    WOULD fire (without executing)."""
    event_payload = {"event": fake_event_name, **fake_details}
    trigger_ok = _match_trigger(rule, fake_event_name, fake_details)
    conditions_ok = _conditions_pass(rule) if trigger_ok else False
    planned = [_sub(a, event_payload) for a in rule.get("actions") or []]
    return {
        "trigger_match": trigger_ok,
        "conditions_pass": conditions_ok,
        "would_execute": trigger_ok and conditions_ok,
        "needs_approval": bool(rule.get("needs_approval")),
        "planned_actions": planned,
    }
