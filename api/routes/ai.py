"""AI chat + history endpoints."""
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth.guard import current_profile, require
from core.memory import load, mutate
from core.orchestrator import chat

router = APIRouter()


class ChatRequest(BaseModel):
    prompt: str
    history: Optional[List[Dict]] = None
    profile: Optional[str] = "admin"


@router.post("/chat")
async def chat_endpoint(req: ChatRequest,
                        caller_profile: str = Depends(require("chat"))):
    if not req.prompt.strip():
        raise HTTPException(400, "Prompt cannot be empty")
    # Mod/Limited cannot escalate to admin — force them to their own profile.
    effective = req.profile or caller_profile
    if caller_profile != "admin" and effective == "admin":
        effective = caller_profile
    return await chat(req.prompt, req.history, effective)


@router.get("/history")
async def get_history(limit: int = 60,
                      _: str = Depends(require("chat"))):
    mem = load()
    hist = mem.get("chat_history") or []
    return {"history": hist[-min(limit, 200):]}


@router.delete("/history")
async def clear_history(_: str = Depends(require("chat"))):
    def _c(s):
        s["chat_history"] = []
    mutate(_c)
    return {"ok": True}
