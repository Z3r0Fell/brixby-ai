"""Behavior learning — thin shim that delegates to core/habits.py.

The original implementation was broken (missing load() call, no timestamps).
This module is kept for backward compatibility but real logic lives in
core/habits.py which uses proper time-bucketed pattern analysis.
"""
from core.habits import record_event, frequent_events, get_routine_summary


def track(event: str) -> None:
    """Record an event occurrence for habit learning."""
    record_event(event)


def frequent():
    """Return event names that have occurred frequently recently."""
    return frequent_events(min_count=4)
