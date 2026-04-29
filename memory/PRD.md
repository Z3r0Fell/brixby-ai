# BRIXBY v3.3 — Product Requirements

## Problem Statement (latest: DB hardening)

MongoDB needs to:
1. Start on OS boot (via systemd)
2. Start before BRIXBY (systemd dependency ordering)
3. Validate on startup and fail loudly if corrupted or unreachable
4. Be as secure, stable, and issue-free as reasonably possible

All of this is addressed in v3.3 via `core/db_health.py`, a preflight check in `backend/server.py`, a `db_maintenance_loop`, and new `/api/admin/db/*` endpoints.

## User Personas

Unchanged from v3.2 — admin, mod, limited.

---

## What's Been Implemented

### v3.3 — Agentic Runner + DB Hardening (2026-01)

**Chat persistence** — History stored in MongoDB via the orchestrator, loaded on Chat-page open via `/api/ai/history`, clearable via DELETE.

**AI-driven dashboard** — `dashboard_extensions` store; chat intent detection for `add card/button/widget`; HTML extensions rendered in sandboxed `<iframe sandbox="allow-same-origin">`; `/api/tasks/dashboard/extensions` CRUD endpoints.

**Home Assistant actually responding** — `orchestrator.chat()` fetches live HA entities on every turn; intent detection with entity name matching fires real `ha.call_service()` calls. `ha_discovery_loop` runs every 60s and emits `ha_entity_added` events.

**Agentic shell runner** — `core/tasks.py` with full lifecycle management (`pending → awaiting_approval → running → waiting_input ⇄ running → succeeded/failed/cancelled`); 24h TTL; voice → Telegram → dashboard escalation with first-reply-wins; allowlist + denylist; chat intent detects `install X` commands.

**DB hardening** — detailed in the section below.

**Version single source of truth** — `core/version.py` feeds every endpoint, the dashboard sidebar, store default state, and `ensure_indexes()` for opportunistic migrations.

---

### Database Hardening (v3.3 Addendum)

**Startup preflight** — `backend/server.py` runs `wait_for_mongo(timeout=30)` and `ensure_indexes()` before importing `api.main`. Raises `RuntimeError` if Mongo is unreachable. Override with `BRIXBY_SKIP_DB_PREFLIGHT=1`.

**`core/db_health.py`** — integrity module:
- `wait_for_mongo()` — retry loop with exponential-ish backoff, capped at 2s.
- `ensure_indexes()` — idempotent; creates `brixby_events_t`, `brixby_tasks_id` (unique), `brixby_tasks_status`, `brixby_tasks_requested_at`. Also forward-migrates stored `state.version` on every boot.
- `health_snapshot()` — cheap, lock-free, safe to poll frequently. Returns Mongo version, per-collection counts, schema sanity check on the singleton state doc, and snapshot history.
- `validate_collections(full=False|True)` — runs native MongoDB `validate()`. Quick (non-locking) for routine checks; full for deep scans when something seems wrong.
- `backup()` — runs `mongodump` to `$BRIXBY_DATA/db_snapshots/snap-YYYYMMDD-HHMMSS/`. Falls back to JSONL export if `mongodump` binary is missing. Prunes to keep the last 3 `snap-*` directories.
- `restore()` — runs `mongorestore`. Path-traversal guarded: `snapshot_path` must resolve under `$BRIXBY_DATA/db_snapshots/`.
- `repair()` — snapshots current DB (labeled `pre-repair-*`, never pruned), then re-inserts every document to rebuild indexes and drop unreadable docs. Always snapshots before touching anything.
- `_heavy_op_lock` — module-level `threading.Lock` serializes backup/restore/repair so concurrent calls can't overlap.

**Background maintenance loop** — `db_maintenance_loop` in `api/main.py`:
- Every 6h: fast validate → Telegram alert + `db_integrity_warning` event on failure.
- Every 24h: automatic snapshot, keeps last 3 (rotated).
- 5-minute startup grace period so boot time isn't affected.

**Admin endpoints** (all under `/api/admin/db/*`):
- `GET /health` — any logged-in profile.
- `POST /validate?full={true|false}` — admin only.
- `POST /backup` — admin only.
- `POST /restore` — admin only, path-traversal guarded.
- `POST /repair` — admin only, requires double-confirmation in UI.

**Settings dashboard — Storage & Integrity card** (full-width):
- Live health: Mongo version, db name, object count, data/storage/index sizes.
- Per-collection table with count and index count.
- Snapshots list.
- Schema indicator: `schema ok` or `schema issue: <error>`.
- Four action buttons: Quick Check, Full Validate, Snapshot, Repair (with confirm dialog and danger styling).
- JSON result pane for raw output.

**OS-level integration**:
- `systemd/brixby@.service` — `After=mongod.service`, `Requires=mongod.service`. `ExecStartPre` waits up to 60s for a mongosh ping. `Restart=on-failure`. Per-user instance template.
- `install.sh` — installs `mongodb-database-tools` (mongodump/mongorestore/mongosh). Hardens `/etc/mongod.conf` to `bindIp: 127.0.0.1`. Enables mongod on boot. Waits 30s for first ping before continuing. Seeds the `brixby` db with indexes. Installs the systemd unit and adds sudoers entries for iptables and the package manager.
- `start.sh` — preflight waits for `mongosh --quiet 'db.adminCommand({ping:1})'` before starting uvicorn. Warns (but doesn't block) if Ollama is absent.

---

### v3.2 — Rules Engine + Telegram Approval + HA-Mapped Blocking + STT Scaffold
### v3.1 — MongoDB + 2-Token Auth + Capability Matrix + HA Bidirectional + Multi-Engine TTS
### v3.0 — Emergent Routing + Seeded Tokens + Ollama Model Dropdown

---

## Test Coverage

- Iteration 1: 21/21 (100%)
- Iteration 2: 28/29 (96.5%, fixed)
- Iteration 3: 22/22 (100%)
- Iteration 4: 27/28 (96.4%, drift fixed at source)
- Iteration 5: 24/24 (100%) backend + 100% frontend — full DB-hardening coverage including preflight success/failure paths, indexes, validate/backup/restore/repair flows, snapshot pruning, restart persistence, and path-traversal guard.

---

## Backlog

### P1 — Polish
- Rate-limit `/api/admin/db/backup` to once per minute (complements the lock).
- Move allowlist check to task-creation time (currently fails on approve).
- Explicit `requires_sudo` flag on tasks so the UI can show an elevated indicator.

### P2 — Features
- Always-listening mic loop (start on hardware detection).
- Scheduled tasks (cron-like — "apt update weekly at 4am").
- Full HA config-flow automation for common integrations.
- Question workflow on tasks (`waiting_input` state with suggested answers).

### P3 — Hardening
- MongoDB auth with auto-generated password in `install.sh`.
- Signed Telegram approvals (HMAC).
- Log redaction for secrets.
- Rate-limit `/api/ai/chat` per profile.

---

## Architecture

```
/app/
├── core/
│   ├── version.py     ← VERSION single source of truth
│   ├── db_health.py   ← DB preflight, validate, backup, restore, repair
│   ├── store.py       → Mongo + JSON fallback
│   ├── tasks.py       → agentic runner
│   ├── rules.py       → WHEN+IF+THEN evaluator
│   ├── orchestrator.py→ chat() with HA entity matching + intent detection
│   ├── telegram.py    → send, buttons, t:/n: + a:/d: callbacks
│   └── ollama.py, profiles.py, config.py, memory.py (shim)
├── api/
│   ├── main.py        → lifespan: autonomy + ha_discovery + db_maintenance loops
│   └── routes/
│       ├── admin.py   → /db/* (health, validate, backup, restore, repair)
│       ├── tasks.py, ai.py, devices.py, voice.py, rules.py
│       ├── ha_webhooks.py, telegram_webhook.py, alexa.py
├── services/ha.py, network.py, voice_engines.py, stt_engines.py, tts.py
├── auth/guard.py
├── systemd/brixby@.service  ← After+Requires mongod.service, ExecStartPre ping loop
├── install.sh              ← hardened Mongo install + config + systemd
├── start.sh                ← preflight ping before uvicorn
├── dashboard/index.html     ← Storage & integrity card with live health
├── backend/server.py        ← preflight wait_for_mongo + ensure_indexes
├── backend/.env, frontend/*
└── .brixby_data/db_snapshots/   ← rotating mongodump backups
```
