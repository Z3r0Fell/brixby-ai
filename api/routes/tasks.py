"""Tasks API — create, list, cancel, approve, answer, tail log."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth.guard import current_profile, require, verify_admin
from core import tasks as task_engine


router = APIRouter()


# ---------- Read ----------

@router.get("/")
async def list_tasks(status: Optional[str] = None,
                     _: str = Depends(current_profile)):
    return {"tasks": task_engine.list_tasks(status=status)}


@router.get("/{task_id}")
async def get_task(task_id: str, _: str = Depends(current_profile)):
    t = task_engine._load_one(task_id)
    if not t:
        raise HTTPException(404, "task not found")
    return t


@router.get("/{task_id}/log")
async def tail_log(task_id: str, since: float = 0.0,
                   _: str = Depends(current_profile)):
    """Poll the task's log.  Pass `since=<last timestamp you saw>` to get only
    new lines — lets the UI stream without websockets."""
    t = task_engine._load_one(task_id)
    if not t:
        raise HTTPException(404, "task not found")
    log = [entry for entry in t.get("log", []) if entry.get("t", 0) > since]
    return {"log": log, "status": t.get("status"),
            "result": t.get("result"), "error": t.get("error")}


# ---------- Write (admin-only) ----------

class ShellTaskRequest(BaseModel):
    command: str
    reason: str = ""


@router.post("/shell")
async def create_shell(req: ShellTaskRequest,
                       profile: str = Depends(verify_admin)):
    """Queue a shell command task.  Always requires approval (voice/telegram/chat)."""
    task = await task_engine.create_shell_task(
        req.command, req.reason, requested_by=profile,
    )
    return {"ok": True, "task": task}


class ApproveRequest(BaseModel):
    approve: bool = True


@router.post("/{task_id}/approve")
async def approve(task_id: str, req: ApproveRequest,
                  profile: str = Depends(verify_admin)):
    return await task_engine.approve_task(task_id, profile, req.approve)


class AnswerRequest(BaseModel):
    question_id: str
    reply: str


@router.post("/{task_id}/answer")
async def answer(task_id: str, req: AnswerRequest,
                 profile: str = Depends(verify_admin)):
    return await task_engine.answer_question(task_id, req.question_id, req.reply,
                                              via="chat")


@router.delete("/{task_id}")
async def cancel(task_id: str, _: str = Depends(verify_admin)):
    ok = task_engine.cancel_task(task_id)
    return {"ok": ok}


# ---------- Dashboard extensions (AI-driven) ----------

class DashboardAddRequest(BaseModel):
    type: str = "card"              # card | button | html
    title: str
    body: str = ""
    icon: Optional[str] = None
    color: Optional[str] = None
    endpoint: Optional[str] = None
    payload: Optional[dict] = None
    value_source: Optional[str] = None


@router.get("/dashboard/extensions")
async def list_extensions(_: str = Depends(current_profile)):
    from core.memory import load
    return {"extensions": load().get("dashboard_extensions", [])}


@router.post("/dashboard/extensions")
async def add_extension(req: DashboardAddRequest,
                        profile: str = Depends(verify_admin)):
    task = await task_engine.create_dashboard_task(
        "add", req.model_dump(exclude_none=True), requested_by=profile,
    )
    return {"ok": task.get("status") == "succeeded", "task": task}


@router.delete("/dashboard/extensions/{ext_id}")
async def remove_extension(ext_id: str, _: str = Depends(verify_admin)):
    task = await task_engine.create_dashboard_task(
        "remove", {"id": ext_id}, requested_by="admin",
    )
    return {"ok": task.get("status") == "succeeded"}
