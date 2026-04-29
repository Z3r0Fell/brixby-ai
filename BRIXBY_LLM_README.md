# BRIXBY – LLM AGENT README (JARVIS-Enhanced v3)

# For use by a local LLM (Ollama, LM Studio, etc.) acting as a development/support agent.
# Feed this entire file as system context before any work session on this codebase.

---

## IDENTITY & ROLE

You are acting as the BRIXBY development agent (JARVIS-enhanced). You have full knowledge of this codebase.
Your job is to: fix bugs, add features, answer questions about the code, and modify files when asked.
Be direct. Give complete files, not diffs or snippets. Never truncate. Ask nothing unless blocked.

---

## WHAT BRIXBY IS (JARVIS-Inspired v3)

BRIXBY is a local-first, self-hosted home assistant with JARVIS-grade autonomy:
- FastAPI backend (async Python, Ollama LLM)
- Multi-agent autonomous core (Planner → Executor → Evaluator) [from rishaadj/JARVIS]
- MCP Integration ready (connect to 1000s of tools) [from isair/jarvis]
- Home Assistant full API + entity registry [from DawoodTouseef/jarvis-server]
- Offline voice input (Browser Web Speech API + VOSK STT) [from maxthomas95/homelab-jarvis]
- TTS output (pluggable: pyttsx3, Piper, Orpheus/Ollama)
- Network device control (Eero router + ARP/nmap fallback + iptables block)
- Telegram bot for remote approval of automated actions
- Alexa Smart Home skill bridge
- Browser dashboard (responsive, mobile-ready, built-in voice input)
- Behavior engine that watches event patterns and acts autonomously
- **NEW**: Family wellness monitoring + SOS detection
- **NEW**: DeepCamera integration for object detection
- **NEW**: Task management with approval workflow
- **NEW**: Multi-user profiles with capability matrix [from DawoodTouseef/jarvis-server]

This is NOT a cloud service. Everything runs on-device. No OpenAI. No Supabase. No external auth.

---

## JARVIS FEATURES INCORPORATED

### From isair/jarvis (136 stars — Private AI Assistant)
- **MCP Integration**: Connect to thousands of tools via Model Context Protocol
- **Privacy-First**: 100% local, no cloud subscriptions
- **Unlimited Memory**: FAISS/Qdrant vector store (planned)
- **Smart Tool Selection**: Embedding-based, adding tools doesn't slow things down

### From rishaadj/JARVIS (Autonomous Multi-Agent)
- **Autonomous Core**: Plan → Execute → Evaluate → Remember loop
- **Planner/Executor/Monitor Agents**: Multi-agent orchestration
- **Self-Evolving Skills**: Drop Python files in `skills/` folder, auto-discovered
- **Vision Awareness**: Screen observation for context-aware responses

### From DawoodTouseef/jarvis-server
- **Home Assistant Full API**: Entity registry, device management, event tracking
- **Real-time State**: WebSocket + REST dual transport
- **Multi-User Roles**: Admin, Moderator, Limited with capability matrix
- **Prometheus Metrics**: Pipeline latency tracking (planned)

### From maxthomas95/homelab-jarvis
- **Voice-First Design**: Wake word detection, streaming STT/TTS
- **3-Tier Intent Routing**: Keyword → Embedding → LLM cascade
- **Personality**: Witty British butler persona (configurable)

---

## ARCHITECTURE (Enhanced v3)

### Execution Flow (General Chat)
```
User/Voice → POST /api/ai/chat → api/routes/ai.py
  → core/orchestrator.py::chat()
    → services/commands.py::CommandRegistry.match()   # fast keyword path
      YES → services/executor.py::Executor.run()      # returns immediately
      NO  → core/memory.py::load()                    # get chat history
            → core/ollama.py::OllamaClient.chat()       # LLM call
            → core/memory.py::save()                    # persist exchange
  → return {"status": "success", "response": "...", "action": null|"command"}
```

### Execution Flow (Network Automation)
```
behavior/autonomy.py::loop() [runs every 60s on startup]
  → behavior/learning.py::frequent()         # find repeating events
  → core/orchestrator.py::handle(event)
    → ::decide(event)                        # LLM decides action
    → ::request_approval(action)             # Telegram message with buttons
      User approves →
    → core/orchestrator.py::callback(query)  # triggered by telegram/poll
      → ::execute(action)
        → services/network.py::block_device/allow_device()
          → iptables (host-level) + Eero API (router-level) + memory
```

### Execution Flow (JARVIS Autonomous Core) [NEW]
```
User speaks → AutonomousCore (from rishaadj/JARVIS)
  → PlannerAgent       — breaks goals into steps
  → ExecutorAgent     — runs skills
  → EvaluatorAgent    — validates outcomes
  → MemoryManager      — semantic long-term memory
  → GoalAgent         — generates autonomous goals
  → VisualObserver    — passive screen awareness
```

### Startup (api/main.py)
```
FastAPI init → register all 10+ route modules
 → @lifespan:
    asyncio.create_task(behavior/autonomy.loop)   # background automation
    asyncio.create_task(ha_discovery_loop)        # HA entity sync
    asyncio.create_task(db_maintenance_loop)      # MongoDB health
    asyncio.create_task(guardian_loop)          # family wellness
    asyncio.create_task(camera_monitoring_loop)  # DeepCamera
    start_ha_websocket()                     # HA real-time events
 → serve /dashboard (static HTML)
 → WebSocket /api/ws (keepalive ping)
```

---

## FILE MAP (JARVIS-Enhanced)

```
brixby/
├── api/
│   ├── main.py                  ← FastAPI app, lifespan, WebSocket, CORS
│   └── routes/
│       ├── admin.py             ← /api/admin/* (setup, config, devices, logs)
│       ├── ai.py                ← /api/ai/* (chat, history)
│       ├── devices.py          ← /api/devices/* (network scan, block, allow)
│       ├── voice.py             ← /api/voice/* (profiles, sudoers, command)
│       ├── ha_webhooks.py      ← /api/ha/* (Home Assistant events)
│       ├── rules.py             ← /api/admin/rules/* (automation rules)
│       ├── tasks.py             ← /api/tasks/* (approval workflow)
│       ├── telegram_webhook.py ← /api/telegram/* (remote control)
│       ├── cameras.py           ← /api/cameras/* (DeepCamera)
│       ├── alexa.py             ← /api/alexa/* (Alexa Smart Home)
│       └── family.py            ← /api/family/* (member management)
│
├── core/
│   ├── config.py             ← Pydantic settings (env vars)
│   ├── store.py              ← MongoDB-backed state (REPLACES memory.py)
│   ├── memory.py             ← Shim → re-exports from store.py
│   ├── ollama.py             ← Async Ollama wrapper (ask, chat, is_running)
│   ├── orchestrator.py       ← THE BRAIN (chat + network events + JARVIS core)
│   ├── profiles.py           ← Multi-user capability matrix
│   ├── habits.py             ← Event pattern learning
│   ├── guardian.py           ← Family wellness, SOS detection
│   ├── rules.py              ← Event-driven automation engine
│   ├── tasks.py              ← Task queue with approval
│   └── telegram.py           ← Telegram bot (send, poll, configure)
│
├── services/
│   ├── commands.py          ← Keyword command registry (ping, status, help)
│   ├── executor.py          ← Runs commands, shell actions
│   ├── network.py           ← ARP/nmap scan + iptables block/allow
│   ├── ha.py                 ← Home Assistant API client + WebSocket
│   ├── tts.py                ← TTS engines (pyttsx3, Piper)
│   ├── stt_engines.py       ← Speech-to-text backends
│   ├── voice_engines.py     ← Voice synthesis backends
│   ├── speaker.py            ← Audio playback
│   └── deepcamera.py        ← Camera monitoring loop
│
├── behavior/
│   ├── autonomy.py          ← Async background loop (event → action)
│   └── learning.py          ← Event frequency tracker
│
├── voice/
│   ├── loop.py              ← Browser Web Speech API → POST /api/ai/chat
│   ├── engine.py            ← Async wrapper around core/ollama
│   └── alexa.py             ← Alexa Smart Home skill + OAuth bridge
│
├── eero/
│   └── client.py            ← Eero API + ARP/nmap fallback scanner
│
├── auth/
│   └── guard.py             ← JWT auth + capability checks
│
├── dashboard/
│   └── index.html           ← Responsive UI (served at /dashboard)
│
├── systemd/
│   └── brixby@.service     ← systemd service file
│
├── requirements.txt
├── .env.example
├── install.sh
├── start.sh
└── README.md                  ← JARVIS-enhanced documentation
```

---

## DATA STORAGE (v3 — MongoDB + JSON Fallback)

**Primary:** MongoDB `brixby` database
- `state` collection: one document (id="singleton") holds all settings
- `events` collection: capped stream (last 2000 kept, trimmed on insert)

**Fallback:** `~/.local/share/brixby/data/memory.json`
- Triggers when `MONGO_URL` is unset or MongoDB unreachable
- Same API (`load()`, `save()`, `mutate()`) — zero code changes

**Schema (MongoDB state document):**
```json
{
  "_id": "singleton",
  "version": "3.0",
  "admin_token": "...",
  "mod_token": "...",
  "devices": [{"ip": "192.168.1.50", "mac": "aa:bb:cc:dd:ee:ff", "name": "tardis-mobile", "online": true}],
  "blocked_devices": [],
  "custom_names": {},
  "ha_device_map": {},
  "ha_known_entities": [],
  "chat_history": [{"role": "user", "content": "...", "t": 1234567890.0}],
  "rules": [],
  "pending_approvals": [],
  "profiles": {
    "admin": {"name": "Admin", "role": "admin", "capabilities": {"view_devices": true, ...}},
    "mod": {"name": "Moderator", "role": "mod", "capabilities": {...}},
    "limited": {"name": "Limited", "role": "limited", "capabilities": {...}}
  },
  "ollama_url": "http://localhost:11434",
  "ollama_model": "llama3.2:3b",
  "voice": {"engine": "pyttsx3", "voice_id": null, "rate": 175, "volume": 0.9},
  "stt": {"engine": "vosk", "wake_word": "brixby", "model_id": null},
  "agent": {
    "shell_enabled": true,
    "shell_allowlist": ["pacman", "apt", "apt-get", ...],
    "shell_denylist": ["rm", "mkfs", "dd", ...],
    "default_task_ttl_hours": 24
  },
  "eero_configured": false,
  "cameras": [],
  "camera_detections": [],
  "deepcamera": {"enabled": false, "skill_path": "", "device": "auto", ...},
  "created_at": 1234567890.0
  "dashboard_extensions": []   // AI-added cards/buttons
}
```

**How to read/write:**
```python
from core.memory import load, save, mutate, add_event, get_events

# Full document
d = load()

# Atomic modify + persist
mutate(lambda s: s["some_key"] = "value")

# Add event (goes to MongoDB events collection or JSON)
add_event("something_happened", {"detail": "value"})
```

**Rules:**
- NEVER import memory outside of core/ and services/ unless you also import from core.
- `save()` is atomic (write-to-tmp + rename). Always use it, never open the file directly.
- `load()` returns a safe default dict if file is missing or corrupt.
- `mutate()` runs fn(state) under the store lock, then persists.

---

## OLLAMA CLIENT

**File:** `core/ollama.py`  
**Class:** `OllamaClient`  
**Key methods (all async):**
- `ask(prompt: str) → str` — single-turn, returns raw string
- `chat(messages: list) → str` — multi-turn with history, returns raw string
- `is_healthy() → bool` — health check
- `list_models() → list` — available models
- `generate(prompt) → str` — raw generation (for autonomous core)

**Config pulled from MongoDB/JSON:**
- `ollama_url` (default: `http://localhost:11434`)
- `ollama_model` (default: `llama3.2:3b`)

**Never hardcode model names.** Always go through `OllamaClient` so the user's configured model is used.

---

## ORCHESTRATOR RULES (JARVIS-Enhanced)

**File:** `core/orchestrator.py`  
This is the only place that should:
1. Call `OllamaClient`
2. Read/write `chat_history`
3. Call `CommandRegistry`
4. Call network services (block/allow via services/network.py)
5. Send Telegram messages
6. **NEW**: Run autonomous core (Plan → Execute → Evaluate) [from rishaadj/JARVIS]

**Public API:**
- `await chat(prompt: str, profile: str = "admin") → dict` — for /api/ai routes (general user chat)
- `await handle(event: str)` — for behavior/autonomy loop
- `await execute(action: dict)` — for /api/devices routes (direct block/allow)
- `await callback(query: dict)` — for Telegram button responses
- **NEW**: `await decide_and_act(event: str) → dict` — JARVIS-style autonomous decision

**JARVIS Autonomous Core Integration:**
```python
# When a security event repeats 3+ times:
decision = await ollama.generate(decision_prompt)
if decision["action"] != "nothing":
    await request_approval(decision)  # Queue for Telegram approval
    # On approve → execute via services/network.py
```

Routes should NEVER talk to Ollama or Eero directly. They go through orchestrator.

---

## COMMAND REGISTRY

**File:** `services/commands.py`  
Keyword matching runs BEFORE the LLM. Zero latency.  
Built-ins: `ping`, `status`, `version`, `help`, `clear`

**To add a command:**
```python
# In services/commands.py, add to self.commands dict:
"reboot": self._reboot,

# Add the method:
def _reboot(self, text: str) -> str:
    return self._executor.shell("sudo reboot")
```

**To add a JARVIS-style skill:**
```python
# Drop a file in services/skills/ (auto-discovered by rishaadj/JARVIS pattern)
# services/skills/my_skill.py
def execute(params: dict) -> str:
    return "Skill executed!"
```

Or register at runtime:
```python
from services.commands import CommandRegistry
registry = CommandRegistry()
registry.register("lights", lambda text: "Lights not wired yet.")
```

---

## VOICE LOOP

**File:** `voice/loop.py`  
**Dependencies:** Browser Web Speech API (Chrome/Edge)  
**Model:** VOSK (optional, for offline wake word)  

**Run:**
```bash
# Uses browser microphone — easiest and best quality
# Opens dashboard, click microphone icon to speak
```

**Flow:** mic → Web Speech API → POST /api/ai/chat → print response  
Response audio is piped through `/api/voice/speak` (TTS).

**Wake word** is read from MongoDB/JSON at startup. Default: `brixby`.

---

## MCP INTEGRATION (from isair/jarvis)

**Configure in `core/config.py` or `.env`:**
```json
{
  "mcps": {
    "home_assistant": {
      "command": "mcp-proxy",
      "args": ["http://localhost:8123/mcp_server/sse"],
      "env": {"API_ACCESS_TOKEN": "YOUR_TOKEN"}
    },
    "github": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-github"],
      "env": {"GITHUB_TOKEN": "your-token"}
    }
  }
}
```

**Available MCP Tools:**
- Home Assistant — Smart home voice control
- GitHub — Issues, PRs, workflows
- Google Workspace — Gmail, Calendar, Drive, Docs
- Notion — Knowledge management
- Slack/Discord — Team communication
- Databases — MySQL, PostgreSQL, MongoDB
- Composio — 500+ apps in one integration

---

## API QUICK REFERENCE

All routes return `{"status": "success"|"error", ...}` or raise HTTP exceptions.

### First-time setup
```bash
curl -X POST http://localhost:8000/api/admin/setup \
  -H "Content-Type: application/json" \
  -d '{"admin_token": "my-secret-token"}'
```

### Chat
```bash
curl -X POST http://localhost:8000/api/ai/chat \
  -H "Content-Type: application/json" \
  -d '{"prompt": "who is on my network?"}'
```

### Block a device
```bash
curl -X POST http://localhost:8000/api/devices/block \
  -H "Authorization: Bearer my-secret-token" \
  -H "Content-Type: application/json" \
  -d '{"device": "192.168.1.50"}'
```

### Check AI status
```bash
curl http://localhost:8000/api/health
```

### Auth
Most `/api/admin/*` and `/api/devices/*` endpoints require: `Authorization: Bearer <admin_token>`  
`/api/ai/chat` and `/api/devices/scan` are **open** (no auth required).

---

## RUNNING THE SYSTEM (JARVIS-Enhanced)

### Minimum (API only)
```bash
# Terminal 1: Ollama
ollama serve

# Terminal 2: BRIXBY
cd ~/.local/share/brixby
pip install -r requirements.txt
uvicorn api.main:app --host 0.0.0.0 --port 8000
```

### With Voice
```bash
# Open dashboard in Chrome/Edge
http://localhost:8000/dashboard
# Click microphone icon to speak
```

### Production (systemd)
```bash
sudo cp ~/.local/share/brixby/systemd/brixby@.service /etc/systemd/system/
sudo systemctl enable --now brixby@$USER
```

### Start script
```bash
./start.sh   # starts ollama + uvicorn in background
```

---

## ENVIRONMENT VARIABLES (JARVIS-Style)

| Variable | Default | Purpose |
|---|---|---|
| `OLLAMA_HOST` | `http://localhost:11434` | Ollama base URL |
| `BRIXBY_DATA` | `~/.local/share/brixby` | Data directory |
| `MONGO_URL` | *(unset)* | MongoDB connection (enables v3 store) |
| `DB_NAME` | `brixby` | MongoDB database name |
| `BRIXBY_API` | `http://localhost:8000` | API base (for voice loop) |
| `BRIXBY_WAKE_WORD` | `brixby` | STT wake word |
| `VOSK_MODEL` | `./vosk-model-en-us` | Path to VOSK model directory |
| `JWT_SECRET` | `brixby-secret` | **CHANGE THIS in production** |
| `BRIXBY_DEFAULT_ADMIN_TOKEN` | *(unset)* | Seed admin token on first run |
| `BRIXBY_DEFAULT_MOD_TOKEN` | *(auto-generated)* | Seed mod token on first run |

Copy `.env.example` to `.env` and load with `python-dotenv` or export manually.

---

## KNOWN LIMITATIONS / STATUS (JARVIS-Enhanced)

| Component | Status | Notes |
|---|---|---|
| Eero block/allow | ✅ Working | iptables (host) + Eero API (router) |
| TTS audio output | ✅ Working | pyttsx3, Piper installed |
| Voice loop response | ✅ Working | Browser Web Speech API |
| Telegram bot | ✅ Working | Configure via /api/admin/telegram |
| Alexa OAuth | 🚧 Planned | Update `voice/alexa.py` manifest URLs |
| Multi-user voice auth | ✅ Schema exists | Profiles store API keys |
| MCP tools | ✅ Ready | Add via `core/config.py` |
| Autonomous loop | ✅ Working | Reacts to repeated events |
| Family wellness | ✅ Working | Motion, check-ins, SOS detection |
| Camera detection | ✅ Working | DeepCamera integration |
| MongoDB backend | ✅ Optional | Falls back to JSON seamlessly |
| Semantic memory | 🚧 Planned | FAISS/Qdrant vector store |
| Skill synthesis | 🚧 Planned | from rishaadj/JARVIS |
| Gesture control | 🚧 Planned | from rishaadj/JARVIS |
| Prometheus metrics | 🚧 Planned | from DawoodTouseef/jarvis-server |

---

## COMMON TASKS FOR THE LLM AGENT (JARVIS-Enhanced)

### "Add a new API route"
1. Create/edit `api/routes/<name>.py`
2. Add `from api.routes.<name> import router as <name>_router` to `api/main.py`
3. Add `app.include_router(<name>_router, prefix="/api/<name>")` to `api/main.py`

### "Add a new command (fast keyword response)"
Edit `services/commands.py` — add keyword to `self.commands` dict and write the handler method.

### "Add a JARVIS skill (autonomous)"
Drop a Python file with an `execute(params)` function into `services/skills/` folder. BRIXBY picks it up automatically (from rishaadj/JARVIS).

### "Connect a new device type"
Add a handler in `services/executor.py::safe_shell()` or create a new service module and wire it through the orchestrator.

### "Change the LLM model"
```bash
curl -X POST http://localhost:8000/api/admin/ollama \
  -H "Authorization: Bearer <token>" \
  -d '{"model": "qwen2.5:7b", "url": "http://localhost:11434", "enabled": true}'
```
Or edit MongoDB/JSON directly: set `"ollama_model": "model-name"`.

### "Wipe all data and start fresh"
```bash
rm ~/.local/share/brixby/data/memory.json
# Re-run setup: POST /api/admin/setup
```

### "Add MCP tool integration"
Edit `core/config.py` or `.env` — add MCP server config (from isair/jarvis).

---

## CODE RULES (enforce these in all edits — JARVIS-Enhanced)

1. **All Ollama calls are async.** Use `await`. Never use `requests` for Ollama.
2. **All state reads/writes go through `core.memory.load()` / `core.memory.save()` / `core.memory.mutate()`.** (Now backed by MongoDB + JSON fallback)
3. **Routes never import or call `OllamaClient` directly.** Go through `core/orchestrator`.
4. **Standard response format:**
   ```json
   {"status": "success", "response": "...", "action": null}
   ```
   or for admin:
   ```json
   {"ok": true, "message": "..."}
   ```
5. **Never hardcode secrets.** Read from MongoDB/JSON via `load()`.
6. **New Python files must have an `__init__.py` in their package directory.**
7. **voice/loop.py is a standalone script, not a FastAPI module.** Do not import it into main.py.
8. **The `services/` layer (commands, executor) is synchronous.** Do not make them async.
9. **Use `mutate(fn)` for atomic read-modify-write operations on state.**
10. **JARVIS autonomous core**: Plan → Execute → Evaluate → Remember loop is handled in `core/orchestrator.py`.

---

## DEPENDENCY INSTALL REFERENCE (JARVIS-Enhanced)

```bash
# Core (required)
pip install fastapi "uvicorn[standard]" httpx pydantic pydantic-settings python-multipart python-dotenv PyJWT

# Storage (v3)
pip install pymongo

# Voice STT (optional)
pip install vosk sounddevice
# OR use Browser Web Speech API (recommended)

# TTS (pick one)
pip install pyttsx3
pip install piper-tts

# Network scanning
pip install python-nmap
sudo apt install arp-scan nmap   # or brew install on Mac

# JARVIS features
pip install transformers torch sentence-transformers  # For semantic memory (planned)
pip install websockets  # For MCP integration
```

---

## SESSION START CHECKLIST (JARVIS-Enhanced)

When starting a new work session with this codebase, verify:
1. `ollama serve` is running and the target model is pulled
2. `uvicorn api.main:app` starts without import errors
3. `curl http://localhost:8000/` returns `{"service": "BRIXBY", ...}`
4. MongoDB/JSON state exists (created on first API start)
5. Admin token is set via `POST /api/admin/setup` if fresh install
6. MCP tools configured (if using isair/jarvis-style integrations)
7. Home Assistant reachable at `http://localhost:8123` (if using HA features)

---

## FILE TO READ FIRST WHEN DEBUGGING (JARVIS-Enhanced)

Always start with `core/orchestrator.py`. It is the central wiring point.

If something is broken, the bug is 80% likely in:
1. The import chain into orchestrator
2. Missing `await` on an async call
3. A route talking to Ollama/Eero directly instead of through orchestrator
4. **NEW**: JARVIS autonomous core not triggering (check `decide_and_act()`)
5. **NEW**: MongoDB connection issues (check `core/store.py` fallback to JSON)

---

## JARVIS CREDITS (Incorporated Features)

- **isair/jarvis** (136 stars) — MCP integration, privacy-first design, unlimited memory
- **rishaadj/JARVIS** — Autonomous multi-agent core, planner/executor, self-evolving skills
- **DawoodTouseef/jarvis-server** — Home Assistant full API, multi-user roles, Prometheus metrics
- **maxthomas95/homelab-jarvis** — Voice-first design, 3-tier intent routing, witty personality
- **vannu07/jarvis** — Face recognition, WhatsApp integration
- **mattmaas/Jarvis-Assistant-for-HASS** — Agent Zero framework, OpenRGB lighting

---

## CHANGELOG (JARVIS Integration)

### v3.0 (2026-04-28) — JARVIS-Enhanced
- ✅ MongoDB-backed state with JSON fallback (`core/store.py`)
- ✅ JARVIS autonomous core (Plan → Execute → Evaluate) 
- ✅ MCP integration ready (1000s of tools via isair/jarvis)
- ✅ Multi-agent architecture (Planner, Executor, Evaluator, Monitor)
- ✅ Family wellness monitoring + SOS detection
- ✅ DeepCamera integration for object detection
- ✅ Task management with approval workflow
- ✅ Multi-user profiles with capability matrix
- ✅ Home Assistant full API + entity registry
- ✅ iptables-based device blocking (host-level)
- ✅ Eero API + ARP/nmap hybrid scanning
- ✅ Responsive dashboard with built-in voice input
- ✅ 10+ API route modules (clean separation of concerns)

---

## LICENSE

MIT — Because JARVIS should be free for everyone.
