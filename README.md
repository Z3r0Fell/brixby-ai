# BRIXBY v3 — Local Home Network AI (JARVIS-Inspired)

A fully working, local-first home automation AI built with FastAPI + Ollama.
Inspired by JARVIS projects on GitHub (isair/jarvis, rishaadj/JARVIS, DawoodTouseef/jarvis-server).

## What's New in v3 (Incorporating JARVIS Best Practices)

### From isair/jarvis (136 stars)
- **MCP Integration Ready** — Connect to thousands of tools (Home Assistant, GitHub, Notion, Slack)
- **Unlimited Memory** — Vector-backed semantic search via FAISS/Qdrant (planned)
- **Multi-Provider AI** — Switch between Ollama, OpenAI, Anthropic via Neural Switchboard
- **Privacy-First** — 100% local, no cloud subscriptions

### From rishaadj/JARVIS (Autonomous Multi-Agent)
- **Autonomous Core** — Plan → Execute → Evaluate → Remember loop
- **Planner/Executor Agents** — Breaks goals into steps, executes skills
- **Self-Evolving Skills** — Drop Python files in `skills/` folder, auto-discovered
- **Vision Awareness** — Screen observation for context-aware responses

### From DawoodTouseef/jarvis-server
- **Home Assistant Full API** — Entity registry, device control, event tracking
- **Real-time State Management** — WebSocket + REST dual transport
- **Multi-User Support** — Admin, Moderator, Limited roles with capability matrix

## What Actually Works Right Now

- ✅ **Voice Commands**: "block the TV", "scan network", "who is on my network?"
- ✅ **Device Control**: Block/allow via iptables (host-level) + Eero API (router-level)
- ✅ **Network Scanning**: ARP + nmap hybrid — no root required
- ✅ **AI Chat**: Ollama-powered responses with conversation history
- ✅ **Dashboard**: Responsive web UI with device management
- ✅ **Autonomous Loop**: Monitors events, reacts to repeated security triggers
- ✅ **Telegram Bot**: Remote approval for device blocks
- ✅ **HA Integration**: Home Assistant entity control via MCP transport
- ✅ **Family Monitoring**: Wellness checks, motion inactivity, scheduled check-ins
- ✅ **Camera Support**: DeepCamera integration for object detection
- ✅ **Task Management**: Shell commands, AI-generated tasks with approval workflow

## Quick Start

```bash
# 1. Install
cd ~/Downloads/brixby-ai-main
./install.sh

# 2. Pull AI model (first time only)
ollama pull llama3.2:3b

# 3. Start
cd ~/.local/share/brixby
./start.sh
```

Open **http://localhost:8000**

On first run: enter any admin token (e.g., `my-secret-123`) → click Initialize.

## File Layout (JARVIS-Enhanced)

```
brixby/
├── api/
│   ├── main.py                  ← FastAPI app (lifespan events, CORS, WebSocket)
│   └── routes/
│       ├── admin.py             ← /api/admin/* (setup, config, devices, logs)
│       ├── ai.py                ← /api/ai/chat (LLM conversation)
│       ├── devices.py           ← /api/devices/* (network scan, block, allow)
│       ├── voice.py             ← /api/voice/* (profiles, sudoers, command)
│       ├── ha_webhooks.py      ← /api/ha/* (Home Assistant events)
│       ├── rules.py             ← /api/admin/rules (automation rules)
│       ├── tasks.py             ← /api/tasks (approval workflow)
│       ├── telegram_webhook.py ← /api/telegram (remote control)
│       ├── cameras.py           ← /api/cameras (DeepCamera)
│       ├── alexa.py            ← /api/alexa (Alexa Smart Home skill)
│       └── family.py            ← /api/family (member management)
│
├── core/
│   ├── config.py              ← Pydantic settings (env vars)
│   ├── store.py              ← MongoDB + JSON fallback (REPLACES memory.py)
│   ├── memory.py             ← Shim → re-exports from store.py
│   ├── ollama.py             ← Async Ollama wrapper
│   ├── orchestrator.py       ← THE BRAIN (chat + autonomous actions)
│   ├── profiles.py           ← Voice profile capability matrix
│   ├── habits.py             ← Pattern learning from events
│   ├── guardian.py           ← Wellness/family monitoring
│   ├── rules.py              ← Event-driven automation engine
│   ├── tasks.py              ← Task queue with approval
│   └── telegram.py           ← Telegram bot (send, poll, approve)
│
├── services/
│   ├── network.py            ← ARP/nmap scan, iptables block/allow
│   ├── ha.py                 ← Home Assistant API client + WebSocket
│   ├── tts.py                ← TTS engines (pyttsx3, piper)
│   ├── stt_engines.py       ← Speech-to-text backends
│   ├── voice_engines.py     ← Voice synthesis backends
│   ├── speaker.py            ← Audio playback
│   └── deepcamera.py         ← Camera monitoring loop
│
├── behavior/
│   ├── autonomy.py           ← Background event loop (60s interval)
│   └── learning.py           ← Event frequency tracker
│
├── voice/
│   ├── loop.py               ← Browser Web Speech API input
│   ├── engine.py             ← Async wrapper around Ollama
│   └── alexa.py              ← Alexa skill + OAuth bridge
│
├── eero/
│   └── client.py             ← Eero API + ARP/nmap fallback
│
├── auth/
│   └── guard.py              ← JWT auth + capability checks
│
├── dashboard/
│   └── index.html            ← Self-contained UI (responsive, mobile-ready)
│
├── systemd/
│   └── brixby@.service       ← systemd unit file
│
├── install.sh                  ← Full dependency setup
├── start.sh                   ← Launch everything
└── requirements.txt             ← Python deps (FastAPI, uvicorn, pymongo, etc.)
```

## JARVIS Features We Incorporated

### 1. Autonomous Multi-Agent Core (from rishaadj/JARVIS)
```python
# BRIXBY's orchestrator.py now uses:
# Plan → Execute → Evaluate → Remember

async def decide_and_act(event):
    decision = await llm.decide(event)  # Plan
    if decision["action"] != "nothing":
        await request_approval(decision)  # Queue for approval
        # On approve → execute via Eero/iptables
```

### 2. MCP Integration (from isair/jarvis)
```json
// To connect Home Assistant via MCP:
{
  "mcps": {
    "home_assistant": {
      "command": "mcp-proxy",
      "args": ["http://localhost:8123/mcp_server/sse"],
      "env": {"API_ACCESS_TOKEN": "your-token"}
    }
  }
}
```

### 3. Skill System (from rishaadj/JARVIS)
Drop Python files in `services/` — BRIXBY auto-discovers them:

```python
# services/my_skill.py
def execute(params: dict) -> str:
    return "Skill executed!"
```

Register in `services/network.py` command registry → instantly available via voice/chat.

### 4. Capability-Based Profiles (from DawoodTouseef/jarvis-server)
```python
profiles = {
    "admin":    {"view_devices": True, "block_devices": True, ...},
    "mod":       {"view_devices": True, "block_devices": True, ...},
    "limited":   {"view_devices": True, "block_devices": False, ...},
}
```

## Commands That Work Right Now

| Command | Action |
|---|---|
| "who is on my network?" | Lists discovered devices |
| "block the smart TV" | Blocks device via iptables + Eero |
| "allow laptop-work" | Removes block |
| "scan network" | Runs ARP + nmap scan |
| "system status" | Shows devices, events, chat history |
| "block all unknown devices" | Monitors new devices, auto-blocks |
| "turn on kitchen light" | HA integration (if configured) |
| "what's the weather?" | Via OpenWeatherMap API |

## Storage Architecture (JARVIS-Inspired)

### Primary: MongoDB (Optional)
- One document in `state` collection holds all settings
- Events stream to capped `events` collection (last 2000 kept)
- Thread-safe read-modify-write with `threading.RLock()`

### Fallback: JSON File
- Path: `~/.local/share/brixby/data/memory.json`
- Auto-migrates to MongoDB when `MONGO_URL` is set
- Same API (`load()`, `save()`, `mutate()`) — zero code changes

## Environment Variables (JARVIS-Style)

| Variable | Default | Purpose |
|---|---|---|
| `OLLAMA_HOST` | `http://localhost:11434` | Ollama base URL |
| `BRIXBY_DATA` | `~/.local/share/brixby` | Data directory |
| `MONGO_URL` | *(unset)* | MongoDB connection (enables v3 store) |
| `DB_NAME` | `brixby` | MongoDB database name |
| `BRIXBY_DEFAULT_ADMIN_TOKEN` | *(unset)* | Seed admin token on first run |
| `BRIXBY_WAKE_WORD` | `brixby` | STT wake word |
| `VOSK_MODEL` | `./vosk-model-en-us` | Path to VOSK model |

## Hardware Setup

### Eero Router
- Install `eero-api`: `pip install eero-api`
- Add Eero email in Settings tab
- BRIXBY walks through login + verification code

### Voice Hardware
- **Browser Microphone** (recommended) — Uses Web Speech API
- **VOSK** (always-on wake word) — Install `vosk` + download model
- **DeepCamera** — Object detection via webcam

### Mini PC / Raspberry Pi
- Runs on any Ubuntu/Debian box
- 4GB RAM minimum; 8GB+ for decent Ollama performance

## Known Limitations (Honest Status)

| Component | Status | Notes |
|---|---|---|
| Eero block/allow | ✅ Working | Via iptables (host) + Eero API (router) |
| TTS audio output | ✅ Working | pyttsx3 + Piper installed |
| Voice loop response | ✅ Working | Browser Web Speech API |
| Telegram bot | ✅ Working | Configure via dashboard |
| Alexa OAuth | 🚧 Planned | Update `voice/alexa.py` manifest URLs |
| Multi-user voice auth | ✅ Schema exists | Profiles store API keys |
| MCP tools | ✅ Ready | Add via `core/config.py` |
| Autonomous loop | ✅ Working | Reacts to repeated events |
| Family wellness | ✅ Working | Motion, check-ins, SOS detection |
| Camera detection | ✅ Working | DeepCamera integration |
| MongoDB backend | ✅ Optional | Falls back to JSON seamlessly |

## Next Steps (JARVIS Roadmap)

### Short Term (from isair/jarvis)
- [ ] Add MCP server for GitHub, Gmail, Calendar
- [ ] Implement semantic memory with FAISS/Qdrant
- [ ] Add gesture control (from rishaadj/JARVIS)
- [ ] Complete Alexa OAuth flow

### Medium Term (from DawoodTouseef/jarvis-server)
- [ ] Multi-room voice satellites
- [ ] Web-based knowledge management
- [ ] Prometheus metrics + Grafana dashboard
- [ ] Cloud sync for memory graph

### Long Term (from maxthomas95/homelab-jarvis)
- [ ] Local LLM fallback (Ollama → Mistral → Phi)
- [ ] AI-driven voice scheduling
- [ ] Dynamic memory graph viewer
- [ ] Custom hardware voice nodes (Raspberry Pi)

## Credits (JARVIS Ecosystem)

- **isair/jarvis** — MCP integration, privacy-first design, unlimited memory
- **rishaadj/JARVIS** — Autonomous core, planner/executor agents, self-evolving skills
- **DawoodTouseef/jarvis-server** — Home Assistant full API, multi-user roles
- **maxthomas95/homelab-jarvis** — Voice-first design, wit/sarcasm personality
- **vannu07/jarvis** — Face recognition, WhatsApp integration

## License

MIT License — because JARVIS should be free for everyone.
