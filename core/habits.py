"""Habit learning engine — detect household routines and surface deviations.

Tracks time-series event patterns to understand the family's daily rhythms:

  - What time lights typically turn on/off in each room
  - When family members' devices appear on the network (wake-up proxy)
  - When the network goes quiet (everyone asleep)
  - Correlated HA state changes (morning routine, bedtime routine)

Generates:
  - A routine summary string for the LLM system prompt
  - Proactive suggestions when behaviour deviates from the norm
  - Predicted next actions (so BRIXBY can pre-empt needs)

Data lives in state["habits"] — updated incrementally on every event.
"""
from __future__ import annotations

import datetime as dt
import math
import time
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

from core.memory import add_event, get_events, load, mutate


# ---------- Internal helpers ----------

def _bucket(ts: float, resolution_minutes: int = 30) -> int:
    """Map a Unix timestamp to a slot index within a week (0 = Mon 00:00)."""
    d = dt.datetime.fromtimestamp(ts)
    minutes_into_week = d.weekday() * 1440 + d.hour * 60 + d.minute
    return minutes_into_week // resolution_minutes


def _bucket_label(slot: int, resolution_minutes: int = 30) -> str:
    minutes_from_mon = slot * resolution_minutes
    day_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    day = day_names[min(minutes_from_mon // 1440, 6)]
    hhmm = dt.time(hour=(minutes_from_mon % 1440) // 60,
                   minute=(minutes_from_mon % 60))
    return f"{day} {hhmm.strftime('%H:%M')}"


# ---------- Event ingestion ----------

def record_event(event_name: str, details: Optional[Dict] = None) -> None:
    """Called from add_event() to update habit counters incrementally."""
    details = details or {}
    slot = _bucket(time.time())

    def _update(s):
        habits = s.setdefault("habits", {})
        counters = habits.setdefault("counters", {})
        key = f"{event_name}:{slot}"
        counters[key] = counters.get(key, 0) + 1
        # Cap counter storage at 5000 entries (2.5 weeks of 30-min slots per event).
        if len(counters) > 5000:
            # Drop the oldest 500 entries.
            sorted_keys = sorted(counters.keys())
            for k in sorted_keys[:500]:
                del counters[k]
        habits["last_updated"] = time.time()
    mutate(_update)


def _safe_int(s: str) -> int:
    try:
        return int(s)
    except (ValueError, TypeError):
        return -1


# ---------- Pattern analysis ----------

def _top_slots(event_name: str, top_n: int = 5) -> List[Tuple[int, int]]:
    """Return the (slot, count) pairs with the highest frequency for an event."""
    mem = load()
    counters = (mem.get("habits") or {}).get("counters") or {}
    prefix = f"{event_name}:"
    slot_counts: Dict[int, int] = defaultdict(int)
    for k, v in counters.items():
        if k.startswith(prefix):
            try:
                slot = int(k[len(prefix):])
                slot_counts[slot] += v
            except ValueError:
                pass
    return sorted(slot_counts.items(), key=lambda x: -x[1])[:top_n]


def get_routine_summary() -> str:
    """Return a human-readable routine summary for the LLM system prompt."""
    lines: List[str] = []

    # When devices typically come online (wake-up proxy).
    device_slots = _top_slots("new_device_seen", 3)
    if device_slots:
        labels = [_bucket_label(s) for s, _ in device_slots]
        lines.append(f"Devices typically appear at: {', '.join(labels)}")

    # When HA lights typically turn on.
    light_slots = _top_slots("ha_state_changed", 3)
    if light_slots:
        labels = [_bucket_label(s) for s, _ in light_slots]
        lines.append(f"Home activity peaks around: {', '.join(labels)}")

    # Most common chat times.
    chat_slots = _top_slots("chat", 3)
    if chat_slots:
        labels = [_bucket_label(s) for s, _ in chat_slots]
        lines.append(f"Family usually interacts with BRIXBY around: {', '.join(labels)}")

    if not lines:
        return ""
    return "Household routines: " + "; ".join(lines) + "."


def detect_deviations() -> List[Dict]:
    """Compare current activity level to the historical baseline for this
    time slot.  Returns a list of deviation dicts when activity is unusually
    high or low."""
    now = time.time()
    slot = _bucket(now)
    mem = load()
    counters = (mem.get("habits") or {}).get("counters") or {}
    deviations: List[Dict] = []

    for event_name in ("ha_state_changed", "new_device_seen", "chat"):
        prefix = f"{event_name}:"
        historical = [v for k, v in counters.items()
                      if k.startswith(prefix) and _safe_int(k[len(prefix):]) == slot]
        if len(historical) < 3:
            continue  # Not enough history.

        avg = sum(historical) / len(historical)
        current_key = f"{prefix}{slot}"
        current = counters.get(current_key, 0)
        if avg == 0:
            continue

        ratio = current / avg
        if ratio < 0.2:  # Much quieter than usual.
            deviations.append({
                "event": event_name,
                "severity": "low_activity",
                "current": current,
                "expected": round(avg, 1),
                "ratio": round(ratio, 2),
                "slot_label": _bucket_label(slot),
            })
        elif ratio > 3.0:  # Much busier than usual.
            deviations.append({
                "event": event_name,
                "severity": "high_activity",
                "current": current,
                "expected": round(avg, 1),
                "ratio": round(ratio, 2),
                "slot_label": _bucket_label(slot),
            })

    return deviations


# ---------- Proactive suggestions ----------

async def generate_proactive_suggestion() -> Optional[str]:
    """Ask the LLM for a proactive suggestion based on current context.
    Returns a short suggestion string, or None if nothing useful to say."""
    from core.ollama import get_ollama
    from core.family import family_context_summary

    ollama = get_ollama()
    if not await ollama.is_healthy():
        return None

    routine = get_routine_summary()
    deviations = detect_deviations()
    family = family_context_summary()

    if not deviations and not routine:
        return None

    dev_text = ""
    for d in deviations[:3]:
        if d["severity"] == "low_activity":
            dev_text += f"- Unusually quiet at {d['slot_label']} (only {d['current']} events vs expected {d['expected']})\n"
        else:
            dev_text += f"- Unusually active at {d['slot_label']} ({d['current']} events vs expected {d['expected']})\n"

    prompt = (
        "You are BRIXBY, a caring home AI assistant.  Based on the context below, "
        "generate ONE short, warm, practical suggestion or check-in message for the family. "
        "Keep it under 2 sentences.  If nothing useful, respond 'none'.\n\n"
        f"Routine: {routine}\n"
        f"Deviations:\n{dev_text or 'None detected'}\n"
        f"{family}\n"
        "Suggestion:"
    )
    try:
        raw = await ollama.generate(prompt)
        suggestion = raw.strip()
        if suggestion.lower() in ("none", "nothing", ""):
            return None
        return suggestion[:300]
    except Exception:
        return None


# ---------- Fix for behavior/learning.py ----------

def frequent_events(min_count: int = 4) -> List[str]:
    """Return event names that have occurred at least min_count times recently.
    This replaces the broken version in behavior/learning.py.
    """
    recent = get_events(500)
    counts: Dict[str, int] = defaultdict(int)
    for e in recent:
        name = e.get("event")
        if name:
            counts[name] += 1
    return [name for name, count in counts.items() if count >= min_count]
