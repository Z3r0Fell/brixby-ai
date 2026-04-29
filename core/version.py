"""Single source of truth for the BRIXBY version string.

Bump this constant when cutting a release — it flows everywhere automatically:
- `/api/admin/status` response
- `/api/admin/backup` envelope
- Sidebar in the dashboard (via /api/admin/config/public)
- Store default state (`core/store.py` mirrors this on read)
"""
VERSION = "3.3.0"
