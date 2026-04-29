"""Two-token auth + capability-based authorization for BRIXBY.

Login profiles: `admin` and `mod` (both require a Bearer token that matches
one of the stored tokens).  `limited` is internal-only — used by
unauthenticated inbound surfaces (Alexa, Telegram from unknown chat IDs,
etc.) — and never sees a login form.

Capabilities are stored per-profile in the state doc (see core/store.py
_default_profiles).  Route handlers declare `Depends(require("scan_network"))`
and we decide admit / reject based on which token was presented.
"""
from __future__ import annotations

import hmac
import secrets
from typing import Optional

from fastapi import Depends, Header, HTTPException

from core.memory import load


# Capabilities that are admin-exclusive and cannot be granted to mod/limited
# even if an admin ticks them in the UI.  Enforced on write (admin.py) and
# re-enforced here on read so a tampered DB can't privilege-escalate.
ADMIN_ONLY_CAPS = {"manage_profiles", "shutdown_services", "backup_restore",
                   "configure_integrations"}


def generate_token(length: int = 24) -> str:
    """URL-safe token, ~32 chars."""
    return secrets.token_urlsafe(length)


def _match_token(presented: str, stored: Optional[str]) -> bool:
    if not stored or not presented:
        return False
    # Constant-time compare — tokens are the only secret gating access.
    return hmac.compare_digest(str(presented), str(stored))


def resolve_profile(token: str) -> Optional[str]:
    """Which profile does this bearer token belong to?  None = no match."""
    mem = load()
    if _match_token(token, mem.get("admin_token")):
        return "admin"
    if _match_token(token, mem.get("mod_token")):
        return "mod"
    return None


def current_profile(authorization: str = Header(None)) -> str:
    """FastAPI dependency — returns the authenticated profile name.

    Raises 401 if the token is missing/invalid, 503 if BRIXBY is not yet
    configured (no admin_token set).  `limited` is never returned here —
    it has no login.
    """
    mem = load()
    if not mem.get("admin_token"):
        raise HTTPException(503, "BRIXBY not configured. Call POST /api/admin/setup first.")
    if not authorization:
        raise HTTPException(401, "Authorization required")
    token = authorization.removeprefix("Bearer ").strip()
    profile = resolve_profile(token)
    if not profile:
        raise HTTPException(401, "Invalid token")
    return profile


def verify_admin(profile: str = Depends(current_profile)) -> str:
    """Admin-only dependency."""
    if profile != "admin":
        raise HTTPException(403, "Admin privileges required")
    return profile


def has_capability(profile: str, capability: str) -> bool:
    """Does this profile (admin/mod/limited) have the given capability?"""
    mem = load()
    profiles = mem.get("profiles", {}) or {}
    pdef = profiles.get(profile)
    if not pdef:
        return False
    # Admin-only caps are hard-enforced regardless of what's stored.
    if capability in ADMIN_ONLY_CAPS and profile != "admin":
        return False
    return bool(pdef.get("capabilities", {}).get(capability, False))


def require(capability: str):
    """FastAPI dependency factory — 403s if the caller's profile lacks the cap."""
    def _guard(profile: str = Depends(current_profile)) -> str:
        if not has_capability(profile, capability):
            raise HTTPException(403, f"Missing capability: {capability}")
        return profile
    return _guard


def require_any(*capabilities: str):
    """403 unless the caller has AT LEAST ONE of the listed capabilities."""
    def _guard(profile: str = Depends(current_profile)) -> str:
        if not any(has_capability(profile, c) for c in capabilities):
            raise HTTPException(403, f"Missing any of: {', '.join(capabilities)}")
        return profile
    return _guard
