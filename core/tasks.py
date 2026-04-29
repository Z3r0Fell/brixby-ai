"""Agentic task runner for BRIXBY.

Handles long-lived, approval-gated, multi-channel-escalating tasks:

- **shell_command** — run a sudo package-manager / systemd / docker command.
  Streams output into the task log, escalates to the human when it hits
  errors that need guidance.
- **ha_add_device / ha_configure** — drive Home Assistant config flows.
- **dashboard_modify** — add/remove cards, buttons, or HTML blocks the AI
  wants on the dashboard.

Escalation chain when a task needs a Yes/No or an answer:
  1. Speak the question out loud (voice engine).
  2. Send a Telegram message with Yes/No buttons (if Telegram is configured).
  3. Show a Pending-Tasks card on the dashboard with the same question.
First channel to reply wins; task resumes or cancels based on the answer.

State machine:
  pending → awaiting_approval → running → waiting_input ⇄ running → succeeded
                                                       ↘ failed / cancelled

Long TTL by default (24h) so the user can be asleep when BRIXBY asks a
question — the task just parks itself and polls for a reply.
"""
from __future__ import annotations

import asyncio
import os
import shlex
import subprocess
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

from core.memory import add_event, load, mutate


# ---------- Mongo access ----------

def _tasks_coll():
    from core.store import _connect, _db, _fallback_to_json
    _connect()
    if _fallback_to_json:
        return None
    return _db.tasks


# _lock removed: was never used (see core/tasks.py)
_active_runners: Dict[str, asyncio.Task] = {}


# ---------- CRUD ----------

def _new_task(kind: str, args: Dict, requested_by: str,
              ttl_hours: Optional[int] = None) -> Dict:
    mem = load()
    ttl = ttl_hours or int((mem.get("agent") or {}).get("default_task_ttl_hours", 24))
    return {
        "id": str(uuid.uuid4()),
        "kind": kind,
        "args": args,
        "status": "pending",
        "requested_by": requested_by,
        "requested_at": time.time(),
        "approved_by": None,
        "approved_at": None,
        "deadline": time.time() + ttl * 3600,
        "log": [],
        "questions": [],
        "result": None,
        "error": None,
    }


def _save(task: Dict):
    coll = _tasks_coll()
    if coll is not None:
        coll.replace_one({"id": task["id"]}, task, upsert=True)
        return
    # JSON fallback: stash under state.tasks
    def _m(s):
        tasks = s.setdefault("_tasks", [])
        for i, t in enumerate(tasks):
            if t.get("id") == task["id"]:
                tasks[i] = task
                return
        tasks.append(task)
    mutate(_m)


def _load_one(task_id: str) -> Optional[Dict]:
    coll = _tasks_coll()
    if coll is not None:
        return coll.find_one({"id": task_id}, {"_id": 0})
    for t in load().get("_tasks", []) or []:
        if t.get("id") == task_id:
            return t
    return None


def list_tasks(status: Optional[str] = None, limit: int = 50) -> List[Dict]:
    coll = _tasks_coll()
    if coll is not None:
        q = {"status": status} if status else {}
        return list(coll.find(q, {"_id": 0}).sort("requested_at", -1).limit(limit))
    all_ = (load().get("_tasks") or [])[::-1]
    if status:
        all_ = [t for t in all_ if t.get("status") == status]
    return all_[:limit]


def _log(task: Dict, level: str, text: str):
    entry = {"t": time.time(), "level": level, "text": text[:4000]}
    task["log"].append(entry)
    # Cap log at 500 entries.
    if len(task["log"]) > 500:
        task["log"] = task["log"][-500:]
    _save(task)


# ---------- Public entrypoints ----------

async def create_shell_task(command: str, reason: str = "",
                            requested_by: str = "admin") -> Dict:
    """Create a shell_command task (user-initiated — always needs approval)."""
    task = _new_task("shell_command", {"command": command, "reason": reason},
                     requested_by)
    _save(task)
    add_event("task_created", {"id": task["id"], "kind": "shell_command",
                               "command": command[:200]})
    asyncio.create_task(_drive_task(task["id"]))
    return task


async def create_dashboard_task(kind: str, payload: Dict,
                                requested_by: str = "ai_chat") -> Dict:
    """Dashboard modifications apply instantly — no approval needed."""
    task = _new_task("dashboard_modify", {"kind": kind, **payload},
                     requested_by, ttl_hours=1)
    task["status"] = "running"
    _save(task)
    result = await _run_dashboard_modify(task)
    task["status"] = "succeeded" if result.get("ok") else "failed"
    task["result"] = result
    if not result.get("ok"):
        task["error"] = result.get("error", "dashboard_modify failed")
    _save(task)
    return task


async def create_ha_config_task(description: str,
                                requested_by: str = "ai_chat") -> Dict:
    """HA config flows are inherently interactive — we record the request and
    surface the exact HA URL the admin needs to visit.  When config_flow
    automation is feasible for a specific integration we'll add it incrementally."""
    task = _new_task("ha_configure", {"description": description}, requested_by)
    _save(task)
    asyncio.create_task(_drive_task(task["id"]))
    return task


def cancel_task(task_id: str, reason: str = "user_cancelled") -> bool:
    t = _load_one(task_id)
    if not t or t["status"] in ("succeeded", "failed", "cancelled"):
        return False
    t["status"] = "cancelled"
    t["error"] = reason
    _log(t, "warn", f"Cancelled: {reason}")
    _save(t)
    runner = _active_runners.pop(task_id, None)
    if runner:
        runner.cancel()
    return True


async def answer_question(task_id: str, question_id: str, reply: str,
                          via: str = "chat") -> Dict:
    t = _load_one(task_id)
    if not t:
        return {"ok": False, "error": "task not found"}
    for q in t.get("questions", []):
        if q.get("id") == question_id and q.get("reply") is None:
            q["reply"] = reply
            q["replied_at"] = time.time()
            q["replied_via"] = via
            _save(t)
            return {"ok": True}
    return {"ok": False, "error": "question not found or already answered"}


async def approve_task(task_id: str, approver: str = "admin",
                       approve: bool = True) -> Dict:
    t = _load_one(task_id)
    if not t:
        return {"ok": False, "error": "task not found"}
    if t["status"] != "awaiting_approval":
        return {"ok": False, "error": f"task is {t['status']}, not awaiting_approval"}
    t["approved_by"] = approver
    t["approved_at"] = time.time()
    if not approve:
        t["status"] = "cancelled"
        t["error"] = "denied_by_user"
        _log(t, "warn", f"Denied by {approver}")
        _save(t)
        return {"ok": True, "approved": False}
    t["status"] = "running"
    _log(t, "info", f"Approved by {approver}")
    _save(t)
    asyncio.create_task(_execute_task(t["id"]))
    return {"ok": True, "approved": True}


# ---------- Drivers ----------

async def _drive_task(task_id: str):
    """Send the approval request and park until a decision arrives (or TTL)."""
    t = _load_one(task_id)
    if not t or t["status"] != "pending":
        return
    t["status"] = "awaiting_approval"
    _save(t)
    await _request_approval(t)
    await _wait_for_status(task_id, {"running", "cancelled", "failed"},
                           timeout=max(60.0, t["deadline"] - time.time()))


async def _wait_for_status(task_id: str, statuses: set, timeout: float = 86400.0):
    end = time.time() + timeout
    while time.time() < end:
        t = _load_one(task_id)
        if not t:
            return None
        if t["status"] in statuses:
            return t
        await asyncio.sleep(2)
    # Timeout: auto-cancel.
    cancel_task(task_id, reason="approval_timeout")
    return None


async def _request_approval(task: Dict):
    """Ask via voice → telegram → dashboard (all three fire; first reply wins)."""
    from core.telegram import send_approval_request
    from services.voice_engines import speak_async

    summary = _human_summary(task)
    # Voice.
    try:
        speak_async(f"BRIXBY needs approval. {summary}")
    except Exception:
        pass
    # Telegram (reuses the rules approval format; callback_data uses "t:<id>").
    try:
        await send_approval_request(
            f"Task: {task['kind']}", f"t:{task['id']}",
            [{"type": task["kind"], "summary": summary}],
        )
    except Exception:
        pass
    add_event("task_approval_requested", {"id": task["id"], "summary": summary})


def _human_summary(task: Dict) -> str:
    k = task["kind"]
    a = task.get("args", {}) or {}
    if k == "shell_command":
        cmd = a.get("command", "")
        return f"Run: {cmd[:200]}" + (f" — {a.get('reason')}" if a.get("reason") else "")
    if k == "ha_configure":
        return f"HA config: {a.get('description', '')[:200]}"
    return f"{k}: {a}"


async def _execute_task(task_id: str):
    """Actually do the work.  Dispatches by task.kind."""
    t = _load_one(task_id)
    if not t or t["status"] != "running":
        return
    _log(t, "info", f"Executing {t['kind']}")
    try:
        if t["kind"] == "shell_command":
            result = await _run_shell(t)
        elif t["kind"] == "ha_configure":
            result = await _run_ha_configure(t)
        elif t["kind"] == "dashboard_modify":
            result = await _run_dashboard_modify(t)
        else:
            result = {"ok": False, "error": f"unknown kind {t['kind']}"}
        t = _load_one(task_id)
        t["result"] = result
        t["status"] = "succeeded" if result.get("ok") else "failed"
        if not result.get("ok"):
            t["error"] = result.get("error", "")
        _save(t)
        add_event("task_finished", {"id": task_id, "status": t["status"]})
    except asyncio.CancelledError:
        raise
    except Exception as e:
        t = _load_one(task_id) or t
        t["status"] = "failed"
        t["error"] = str(e)
        _log(t, "error", str(e))
        _save(t)


# ---------- shell_command ----------

def _shell_allowed(command: str) -> Optional[str]:
    """Returns None if allowed, otherwise a human-readable refusal reason."""
    mem = load()
    agent = mem.get("agent") or {}
    if not agent.get("shell_enabled", True):
        return "Shell execution is disabled in Settings → Agent."

    try:
        tokens = shlex.split(command)
    except ValueError as e:
        return f"Could not parse command ({e})"
    if not tokens:
        return "empty command"

    first = tokens[0].lower()
    if first == "sudo" and len(tokens) > 1:
        first = tokens[1].lower()

    allowlist = [s.lower() for s in agent.get("shell_allowlist") or []]
    denylist = [s.lower() for s in agent.get("shell_denylist") or []]

    if first in denylist:
        return f"Refused — `{first}` is on the denylist."
    if allowlist and first not in allowlist:
        return f"Refused — `{first}` is not on the allowlist (edit in Settings → Agent)."
    return None


async def _run_shell(task: Dict) -> Dict:
    cmd_str = task["args"].get("command", "")
    refusal = _shell_allowed(cmd_str)
    if refusal:
        _log(task, "error", refusal)
        return {"ok": False, "error": refusal}

    # Force non-interactive for apt/pacman so prompts don't hang the process.
    env = {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}
    if not cmd_str.lstrip().startswith("sudo "):
        cmd_str = "sudo -n " + cmd_str

    _log(task, "info", f"$ {cmd_str}")
    proc = await asyncio.create_subprocess_shell(
        cmd_str, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT, env=env,
    )

    async def _stream():
        assert proc.stdout is not None
        while True:
            line = await proc.stdout.readline()
            if not line:
                break
            _log(task, "info", line.decode(errors="replace").rstrip())

    try:
        await asyncio.wait_for(_stream(), timeout=600)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        _log(task, "error", "command timed out after 10 minutes")
        return {"ok": False, "error": "timeout"}

    rc = await proc.wait()
    _log(task, "info", f"exit code {rc}")
    if rc != 0:
        return {"ok": False, "exit_code": rc,
                "error": f"command exited with {rc}; see task log for details"}
    return {"ok": True, "exit_code": rc}


# ---------- ha_configure ----------

async def _run_ha_configure(task: Dict) -> Dict:
    from services.ha import get_ha
    desc = task["args"].get("description", "")
    ha = get_ha()
    if not await ha.is_healthy():
        _log(task, "error", "HA not reachable")
        return {"ok": False, "error": "Home Assistant not reachable"}
    # For now we surface the flow URL + record the request.  Full config-flow
    # automation is per-integration and will be added incrementally.
    base = ha.base
    url = f"{base}/config/integrations/dashboard"
    _log(task, "info", f"Open HA config integrations page: {url}")
    _log(task, "info", f"Description: {desc}")
    return {
        "ok": True, "manual_step_required": True,
        "ha_url": url,
        "next_steps": [
            f"Open {url}",
            "Click '+ Add Integration'",
            f"Search for: {desc}",
            "Follow the prompts — BRIXBY will notice the new entity within 60 seconds.",
        ],
    }


# ---------- dashboard_modify ----------

async def _run_dashboard_modify(task: Dict) -> Dict:
    kind = task["args"].get("kind")
    if kind == "add":
        return _dashboard_add(task["args"])
    if kind == "remove":
        return _dashboard_remove(task["args"].get("id") or "")
    if kind == "clear":
        def _c(s):
            s["dashboard_extensions"] = []
        mutate(_c)
        return {"ok": True, "cleared": True}
    return {"ok": False, "error": f"unknown dashboard_modify kind {kind}"}


def _dashboard_add(args: Dict) -> Dict:
    from core.memory import mutate as _mutate
    ext_id = args.get("id") or f"ext-{uuid.uuid4().hex[:8]}"
    ext_type = args.get("type", "card")  # card | button | html
    if ext_type not in ("card", "button", "html"):
        return {"ok": False, "error": f"unknown extension type {ext_type}"}
    ext = {
        "id": ext_id,
        "type": ext_type,
        "title": args.get("title", "Untitled")[:120],
        "body": args.get("body", ""),             # For cards: text. For html: sanitized HTML.
        "icon": args.get("icon", "fa-sparkles"),
        "color": args.get("color", "blue"),
        "endpoint": args.get("endpoint"),         # Button: which API to POST to on click.
        "payload": args.get("payload"),           # Button: JSON body.
        "value_source": args.get("value_source"), # Card: "ha:<entity>" or "brixby:<stat>"
        "created_at": time.time(),
    }

    def _add(s):
        exts = s.setdefault("dashboard_extensions", [])
        # Replace by id if exists.
        exts = [e for e in exts if e.get("id") != ext_id]
        exts.append(ext)
        # Cap at 50 to prevent runaway AI adds.
        s["dashboard_extensions"] = exts[-50:]
    _mutate(_add)
    return {"ok": True, "extension": ext}


def _dashboard_remove(ext_id: str) -> Dict:
    from core.memory import mutate as _mutate
    removed = [False]

    def _rm(s):
        exts = s.get("dashboard_extensions", []) or []
        new = [e for e in exts if e.get("id") != ext_id]
        removed[0] = len(new) != len(exts)
        s["dashboard_extensions"] = new
    _mutate(_rm)
    return {"ok": removed[0]}
