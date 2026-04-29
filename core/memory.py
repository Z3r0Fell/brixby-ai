"""Backward-compat shim — all state now lives in `core/store.py` (MongoDB
with JSON fallback).  This module re-exports the public API so existing
imports like `from core.memory import load, mutate, add_event` keep working
without touching every call site.
"""
from core.store import (  # noqa: F401
    load,
    save,
    mutate,
    add_event,
    get_events,
    get_devices,
    add_device,
    get_custom_names,
    set_custom_name,
    get_display_name,
    append_chat,
    ensure_data_dir,
    store_status,
)
