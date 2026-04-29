"""LLM-facing conversation + action orchestration.

Responsibilities:

1. Chat with the LLM using a system prompt that includes live BRIXBY +
   Home Assistant context (devices, blocked, HA entities).
2. Detect user intents in the USER PROMPT ONLY (never the model's reply):
   block / allow / scan / HA toggle / HA set-value / shell-install /
   dashboard-modify.  Execute the matching action.
3. Persist chat history (so refreshing the Chat page doesn't lose the
   conversation) and fire a `chat` event for the rules engine.
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Dict, List, Optional

from core.memory import add_event, load, mutate
from core.ollama import get_ollama
from core.profiles import get_profile
from services.network import allow_device, block_device, scan_network
from services.tts import speak_async


# ---------- HA helpers ----------

_TOGGLE_WORDS = {
    "turn on":  ("turn_on",  True),
    "turn off": ("turn_off", False),
    "switch on":  ("turn_on",  True),
    "switch off": ("turn_off", False),
    "power on":  ("turn_on",  True),
    "power off": ("turn_off", False),
    "enable":    ("turn_on",  True),
    "disable":   ("turn_off", False),
    "open":      ("open_cover", True),
    "close":     ("close_cover", False),
    "lock":      ("lock", None),
    "unlock":    ("unlock", None),
}

_NUMERIC_RE = re.compile(r"\b(set|dim|brighten|change)\s+(?:the\s+)?(.+?)\s+(?:to\s+)?(\d+)\s*%?", re.I)


async def _match_entity(prompt_lower: str, entities: List[Dict]) -> Optional[Dict]:
    """Fuzzy-match an HA entity from the user's prompt.

    Preference order: longer friendly_name first (so "kitchen ceiling light"
    beats "kitchen light"); falls back to entity_id substring match.
    """
    candidates: List[Dict] = []
    for e in entities:
        fn = (e.get("attributes") or {}).get("friendly_name") or ""
        eid = e.get("entity_id") or ""
        tokens = [t for t in (fn.lower(), eid.lower().replace("_", " ").split(".", 1)[-1])
                  if t]
        for t in tokens:
            if t and t in prompt_lower:
                candidates.append((len(t), e))
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][1]


async def _detect_ha_action(prompt: str, ha_entities: List[Dict]) -> Optional[Dict]:
    """Returns {domain, service, entity_id, data?} or None."""
    pl = prompt.lower()
    # Numeric "set X to N%" pattern first (lights, covers, volumes).
    m = _NUMERIC_RE.search(prompt)
    if m:
        ent_name_fragment = m.group(2).strip().lower()
        value = int(m.group(3))
        e = await _match_entity(ent_name_fragment, ha_entities)
        if e:
            eid = e["entity_id"]
            dom = eid.split(".", 1)[0]
            if dom == "light":
                return {"domain": "light", "service": "turn_on",
                        "entity_id": eid,
                        "data": {"brightness_pct": max(0, min(100, value))}}
            if dom == "cover":
                return {"domain": "cover", "service": "set_cover_position",
                        "entity_id": eid,
                        "data": {"position": max(0, min(100, value))}}
            if dom == "media_player":
                return {"domain": "media_player", "service": "volume_set",
                        "entity_id": eid,
                        "data": {"volume_level": max(0.0, min(1.0, value / 100.0))}}
            if dom == "climate":
                return {"domain": "climate", "service": "set_temperature",
                        "entity_id": eid, "data": {"temperature": value}}

    # Verb-based toggles.
    for phrase, (service, _on) in _TOGGLE_WORDS.items():
        if phrase in pl:
            fragment = pl.split(phrase, 1)[1]
            e = await _match_entity(fragment, ha_entities)
            if e:
                eid = e["entity_id"]
                dom = eid.split(".", 1)[0]
                # Pick the right service domain for each entity type.
                if service in ("turn_on", "turn_off"):
                    if dom not in ("light", "switch", "input_boolean", "fan",
                                   "media_player", "automation", "script"):
                        dom = "homeassistant"  # Generic turn_on/off.
                return {"domain": dom, "service": service, "entity_id": eid}
    return None


async def _detect_install_intent(prompt: str) -> Optional[str]:
    """Returns a package name if the user is asking for an install, else None."""
    pl = prompt.lower()
    patterns = [
        r"\binstall\s+([a-zA-Z0-9][\w\-\.\+]*)",
        r"\bapt\s+install\s+([\w\-\.\+]+)",
        r"\bpacman\s+-s\s+([\w\-\.\+]+)",
    ]
    for p in patterns:
        m = re.search(p, pl)
        if m:
            return m.group(1)
    return None


async def _detect_dashboard_intent(prompt: str, ollama=None) -> Optional[Dict]:
    """Returns a dashboard_extensions payload or None."""
    pl = prompt.lower()

    # Explicit card/button/widget/tile add request.
    if re.search(r"\b(add|create|put)\b.*\b(card|button|widget|tile)\b", pl):
        title_m = re.search(
            r"(?:card|button|widget|tile)[^a-z0-9]*(?:for|labeled|called|named)?\s*"
            r"['\"]?([a-zA-Z0-9 _\-]{2,60})['\"]?", prompt)
        title = (title_m.group(1).strip() if title_m else "AI Quick Action").title()
        typ = "button" if "button" in pl else "card"
        ext: Dict = {"type": typ, "title": title, "body": "Added by AI chat.",
                     "icon": "fa-sparkles"}
        # Ask the LLM to wire up a real endpoint for action buttons.
        if typ == "button" and ollama:
            spec = await _llm_button_spec(prompt, title, ollama)
            if spec:
                ext.update(spec)
        return ext

    # UI-feature requests: sorting, filtering, searching, organizing a tab/list.
    if re.search(
        r"\b(add|enable|put|create|show|give|make)\b.{0,40}\b(sort|sorting|filter|search|organiz)\b"
        r"|\b(sort|filter|search)\b.{0,30}\b(device|network|list|entit|home)\b"
        r"|\b(make|enable).{0,20}(sort|filter|search)able\b",
        pl,
    ):
        tab_hint = ""
        if "device" in pl or "network" in pl:
            tab_hint = " Open the Devices tab and use the Sort dropdown at the top."
        elif "ha" in pl or "home assistant" in pl or "entit" in pl:
            tab_hint = " Open the Home Assistant tab and use the domain filter."
        return {
            "type": "card",
            "title": "Sort & Filter",
            "icon": "fa-arrow-up-wide-short",
            "color": "violet",
            "body": f"Sort and filter controls are built into the dashboard.{tab_hint}",
        }

    # Dashboard layout / display changes that don't match explicit card/button patterns.
    if re.search(
        r"\b(add|create|show|display|put)\b.{0,40}\b(feature|control|tool|shortcut|quick.?action)\b",
        pl,
    ):
        if ollama:
            spec = await _llm_button_spec(prompt, "Quick Action", ollama)
            if spec:
                return {"type": "button", "title": "Quick Action",
                        "icon": "fa-bolt", **spec}
        return {"type": "card", "title": "Quick Action", "icon": "fa-bolt",
                "body": "Added by AI chat."}

    # Remove/clear
    if re.search(r"\b(remove|delete|clear)\b.*\b(card|button|widget|extension|addition)s?\b", pl):
        return {"_action": "clear"}

    return None


async def _llm_button_spec(prompt: str, title: str, ollama) -> Optional[Dict]:
    """Ask the LLM to return endpoint+payload for a button, or None if not applicable."""
    spec_prompt = (
        f"User wants a dashboard button titled '{title}': \"{prompt}\"\n\n"
        "If this button should call a known BRIXBY API, respond with JSON only.\n"
        "Otherwise respond with: null\n\n"
        "Known API endpoints (POST only):\n"
        "  /api/devices/scan — scan the network (no payload needed)\n"
        "  /api/devices/ha/control — HA entity control, "
        "payload: {\"entity_id\":\"light.kitchen\",\"action\":\"turn_on|turn_off|toggle\"}\n"
        "  /api/devices/block — block device, payload: {\"device\":\"192.168.1.x\"}\n\n"
        "Respond ONLY with one of:\n"
        "  {\"endpoint\": \"/api/...\", \"payload\": {...}}\n"
        "  null"
    )
    try:
        raw = await ollama.generate(spec_prompt)
        clean = raw.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        if clean.lower() in ("null", "none", ""):
            return None
        spec = json.loads(clean)
        if isinstance(spec, dict) and spec.get("endpoint"):
            return {"endpoint": spec["endpoint"], "payload": spec.get("payload")}
    except Exception:
        pass
    return None


def _detect_package_manager() -> Optional[str]:
    import shutil
    for pm in ("pacman", "apt", "apt-get", "dnf", "yum", "zypper"):
        if shutil.which(pm):
            return pm
    return None


# ---------- Main chat entrypoint ----------

async def chat(prompt: str, history: List[Dict] = None,
               profile: str = "admin") -> Dict[str, Any]:
    ollama = get_ollama()
    mem = load()
    devices = mem.get("devices", [])
    blocked = mem.get("blocked_devices", [])

    profile_data = get_profile(profile)
    if not profile_data:
        return {"response": "Unknown profile. Use admin, mod, or limited.",
                "action": None}

    # Pull live HA entities so the model + action detector both see them.
    ha_entities: List[Dict] = []
    from services.ha import get_ha
    ha = get_ha()
    if await ha.is_healthy():
        ha_entities = await ha.get_entities()

    # Build a compact context for the LLM.
    device_list = ", ".join(
        [f"{d.get('name','?')} ({d.get('ip','?')})" for d in devices[-10:]]
    ) or "none discovered yet"
    blocked_list = ", ".join(blocked[-5:]) if blocked else "none"
    ha_summary = _summarize_ha(ha_entities)

    from core.family import family_context_summary
    from core.habits import get_routine_summary
    family_summary = family_context_summary()
    routine_summary = get_routine_summary()

    system = (
        f"You are BRIXBY, a caring and vigilant home AI assistant for the "
        f"{profile_data['name']} ({profile_data['role']}) profile.\n"
        f"Your primary mission is keeping this family safe and comfortable, "
        f"especially family members with medical needs.\n"
        f"Network devices: {device_list}\n"
        f"Blocked: {blocked_list}\n"
        f"Home Assistant: {'connected' if ha_entities else 'offline'}. "
        f"{ha_summary}\n"
        + (f"{family_summary}\n" if family_summary else "")
        + (f"{routine_summary}\n" if routine_summary else "")
        + "If the user asks to control something, say briefly what you'll do — "
        "the system will execute the real action (block/allow, HA turn on/off/"
        "set, scan, install app, add dashboard card).  Be concise and warm.\n"
        "If you detect distress, urgency, or an SOS in the message, acknowledge "
        "it immediately and let them know help is being alerted.\n"
        "Dashboard capabilities: the Devices tab has sort controls (by name, "
        "IP, or online status); the HA tab has a domain filter.  You can add "
        "cards, buttons, and widgets to the home page via chat."
    )

    messages = (history or [])[-8:] + [{"role": "user", "content": prompt}]
    response = await ollama.chat(messages, system=system)

    # --- Action detection (on the user prompt only) ---
    action: Optional[str] = None
    target: Optional[str] = None
    side_effects: List[Dict] = []

    caps = profile_data.get("capabilities") or {}
    pl = prompt.lower()

    # 0. Dashboard-creation fast-path (admin only).
    #    Run BEFORE block/scan/allow so that "add a scan button" creates a
    #    button rather than triggering an actual scan, and "add a block button"
    #    doesn't accidentally block a device.  Only fires when the prompt
    #    starts with an explicit creation verb.
    if action is None and profile == "admin" and re.match(
            r"^\s*(add|create|put|make|build|generate|show me)\b", pl):
        dash = await _detect_dashboard_intent(prompt, ollama=ollama)
        if dash:
            from core.tasks import create_dashboard_task
            if dash.get("_action") == "clear":
                t = await create_dashboard_task("clear", {})
            else:
                t = await create_dashboard_task("add", dash)
            action = "dashboard_modify"
            side_effects.append({"task": t.get("id"), "result": t.get("result")})

    # 1. Block / allow / scan (BRIXBY-side).
    if action is None:
        if ("block" in pl or "deny" in pl) and caps.get("block_devices"):
            for d in devices:
                ip = d.get("ip") or ""
                name = (d.get("name") or "").lower()
                if (ip and ip in prompt) or (name and name in pl):
                    target = ip or d.get("name")
                    action = "block"
                    await block_device(target)
                    break
        elif ("allow" in pl or "unblock" in pl) and caps.get("allow_devices"):
            for b in blocked:
                if b in prompt or b.lower() in pl:
                    target = b
                    action = "allow"
                    await allow_device(b)
                    break
        elif "scan" in pl or "who is on" in pl or "who's on" in pl:
            if caps.get("scan_network"):
                action = "scan"
                await asyncio.to_thread(scan_network)

    # 2. HA control.
    if action is None and ha_entities and caps.get("control_ha"):
        ha_action = await _detect_ha_action(prompt, ha_entities)
        if ha_action:
            ok = await ha.call_service(
                ha_action["domain"], ha_action["service"],
                entity_id=ha_action["entity_id"],
                data=ha_action.get("data"),
            )
            action = "ha_call"
            target = ha_action["entity_id"]
            side_effects.append({"ha_call": ha_action, "ok": ok})

    # 3. Dashboard modification (non-creation intents: remove/clear, or prompts
    #    that didn't start with a creation verb but still match dashboard patterns).
    if action is None and profile == "admin":
        dash = await _detect_dashboard_intent(prompt, ollama=ollama)
        if dash:
            from core.tasks import create_dashboard_task
            if dash.get("_action") == "clear":
                t = await create_dashboard_task("clear", {})
            else:
                t = await create_dashboard_task("add", dash)
            action = "dashboard_modify"
            side_effects.append({"task": t.get("id"),
                                 "result": t.get("result")})

    # 4. SOS / emergency keyword detection.
    if action is None and re.search(
        r"\b(sos|help me|emergency|i fell|i feel faint|call 911|call for help|"
        r"i can't breathe|chest pain|i need help|mayday)\b", pl
    ):
        action = "sos"
        from core.guardian import handle_sos
        from core.family import get_member_by_name
        # Try to identify which family member is asking.
        member = None
        for m in (load().get("family_members") or []):
            if m.get("name", "").lower() in pl:
                member = m
                break
        asyncio.create_task(handle_sos(
            member.get("name") if member else None,
            location_hint="via chat"
        ))
        response = ("🚨 Emergency alert sent to the admin immediately. "
                    "Help is on the way. Stay calm — I'm watching over you.")

    # 5. Shell install (admin only — always queued for approval).
    if action is None and profile == "admin" and caps.get("configure_integrations"):
        pkg = await _detect_install_intent(prompt)
        if pkg:
            pm = _detect_package_manager()
            if pm:
                cmd = {
                    "pacman":  f"pacman -S --noconfirm {pkg}",
                    "apt":     f"apt-get install -y {pkg}",
                    "apt-get": f"apt-get install -y {pkg}",
                    "dnf":     f"dnf install -y {pkg}",
                    "yum":     f"yum install -y {pkg}",
                    "zypper":  f"zypper install -y {pkg}",
                }[pm]
                from core.tasks import create_shell_task
                t = await create_shell_task(cmd, reason=f"Install {pkg}",
                                             requested_by=profile)
                action = "shell_queued"
                target = pkg
                side_effects.append({"task_id": t["id"], "status": t["status"],
                                     "command": cmd})
                response = (f"{response}\n\nI've queued `{cmd}` — it'll run "
                            f"once you approve (voice, Telegram, or the Tasks page).")
            else:
                response = f"{response}\n\n(No supported package manager found here.)"

    # --- Persist chat + fire rules ---
    def _save_chat(s):
        hist = s.setdefault("chat_history", [])
        hist.append({"role": profile, "content": prompt})
        hist.append({"role": "assistant", "content": response})
        if len(hist) > 120:
            s["chat_history"] = hist[-120:]
    mutate(_save_chat)

    add_event("chat", {"profile": profile, "prompt": prompt[:80],
                       "action": action, "target": target})

    # Speak the response (headless-safe).
    try:
        speak_async(response, profile)
    except Exception:
        pass

    return {
        "response": response,
        "action": action,
        "target": target,
        "profile": profile,
        "side_effects": side_effects,
    }


def _summarize_ha(entities: List[Dict]) -> str:
    if not entities:
        return "No entities visible."
    by_domain: Dict[str, int] = {}
    samples: List[str] = []
    for e in entities[:200]:
        dom = e.get("entity_id", "").split(".", 1)[0]
        by_domain[dom] = by_domain.get(dom, 0) + 1
    for e in entities[:8]:
        fn = (e.get("attributes") or {}).get("friendly_name") or e.get("entity_id", "")
        samples.append(f"{fn} ({e.get('state', '?')})")
    parts = [f"{c} {d}" for d, c in sorted(by_domain.items(), key=lambda x: -x[1])[:6]]
    return f"Visible: {', '.join(parts)}. Sample: {'; '.join(samples)}."


# ---------- Autonomous decide_and_act (used by the autonomy loop) ----------

async def decide_and_act(event: str) -> Dict:
    """Ask the model whether a repeated security event warrants auto-action."""
    ollama = get_ollama()
    mem = load()

    prompt = (
        f"Network security event repeated: {event}\n"
        f"Known devices: {len(mem.get('devices', []))}\n"
        f"Already blocked: {mem.get('blocked_devices', [])}\n\n"
        'Decide whether to block, allow, or do nothing.  Respond ONLY with '
        'JSON, no prose:\n'
        '{"action": "block|allow|nothing", "target": "ip-or-name-or-null", '
        '"reason": "short explanation"}'
    )

    raw = ""
    try:
        raw = await ollama.generate(prompt)
        clean = raw.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        decision = json.loads(clean)
    except json.JSONDecodeError as e:
        print(f"decide_and_act: JSON parse failed: {e} | raw: {raw[:200]!r}")
        return {"action": "nothing"}
    except Exception as e:
        print(f"decide_and_act: error: {e}")
        return {"action": "nothing"}

    if decision.get("action") == "block" and decision.get("target"):
        await block_device(decision["target"])
        add_event("autonomous_block", decision)
        return decision
    return decision or {"action": "nothing"}
