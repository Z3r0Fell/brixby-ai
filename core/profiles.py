"""Legacy profile helpers.  New code should use `auth.guard.has_capability`.

This module remains so the existing orchestrator can still call
`get_profile(name)` and read `can_block` without changes.
"""
from typing import Dict, Optional

from core.memory import load


def get_profiles() -> Dict:
    return (load().get("profiles") or {})


def get_profile(name: str) -> Optional[Dict]:
    """Returns the profile dict including a synthesized `can_block` field
    derived from the capability matrix, so legacy callers keep working."""
    profiles = get_profiles()
    p = profiles.get(name.lower())
    if not p:
        return None
    caps = p.get("capabilities", {}) or {}
    # Synthesize the legacy shape the orchestrator expects.
    return {
        **p,
        "can_block": bool(caps.get("block_devices")),
        "can_configure": bool(caps.get("configure_integrations")),
    }


def is_allowed(profile_name: str, capability: str) -> bool:
    p = get_profile(profile_name)
    if not p:
        return False
    return bool(p.get("capabilities", {}).get(capability, False))
