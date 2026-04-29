"""Rules engine CRUD + test endpoints (admin only)."""
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth.guard import require
from core import rules as rules_engine


router = APIRouter()


class RuleIn(BaseModel):
    id: Optional[str] = None
    name: str
    enabled: bool = True
    trigger: Dict[str, Any]
    conditions: Optional[List[Dict[str, Any]]] = None
    actions: List[Dict[str, Any]]
    needs_approval: bool = False
    approval_via: str = "telegram"


class RuleTestIn(BaseModel):
    rule: RuleIn
    event: str
    details: Optional[Dict[str, Any]] = None


@router.get("/")
async def list_rules(_: str = Depends(require("manage_profiles"))):
    return {"rules": rules_engine.list_rules()}


@router.post("/")
async def upsert_rule(rule: RuleIn, _: str = Depends(require("manage_profiles"))):
    if not rule.name.strip():
        raise HTTPException(400, "name required")
    if not rule.actions:
        raise HTTPException(400, "at least one action required")
    saved = rules_engine.save_rule(rule.model_dump())
    return {"ok": True, "rule": saved}


@router.delete("/{rule_id}")
async def delete_rule(rule_id: str, _: str = Depends(require("manage_profiles"))):
    ok = rules_engine.delete_rule(rule_id)
    if not ok:
        raise HTTPException(404, "rule not found")
    return {"ok": True}


@router.post("/test")
async def test(req: RuleTestIn, _: str = Depends(require("manage_profiles"))):
    return await rules_engine.test_rule(
        req.rule.model_dump(), req.event, req.details or {},
    )
