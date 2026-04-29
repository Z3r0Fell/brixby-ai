"""Camera management + DeepCamera integration endpoints.

Routes:
    GET  /api/cameras                        — list cameras
    POST /api/cameras                        — add camera
    PUT  /api/cameras/{id}                   — update camera
    DELETE /api/cameras/{id}                 — remove camera
    GET  /api/cameras/{id}/snapshot          — latest JPEG snapshot
    POST /api/cameras/{id}/analyze           — on-demand detection run
    GET  /api/cameras/detections             — recent detection log
    GET  /api/cameras/deepcamera/status      — skill subprocess status
    POST /api/cameras/deepcamera/config      — save DeepCamera settings
    POST /api/cameras/deepcamera/test        — test skill path + startup
    POST /api/cameras/webhook                — receive push events from Aegis
"""
from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from auth.guard import require
from core.memory import load, mutate

router = APIRouter()


# ── Schemas ───────────────────────────────────────────────────────────────────

class CameraIn(BaseModel):
    name: str
    source: str = "ha"            # ha | rtsp
    entity_id: str = ""           # HA camera entity, e.g. camera.front_door
    rtsp_url: str = ""            # RTSP stream URL
    enabled: bool = True
    detect_enabled: bool = True
    person_alert_cooldown_s: int = 300
    fall_window_s: int = 120
    alerts: Dict[str, bool] = {"person": True, "fall": True}


class CameraUpdate(BaseModel):
    name: Optional[str] = None
    source: Optional[str] = None
    entity_id: Optional[str] = None
    rtsp_url: Optional[str] = None
    enabled: Optional[bool] = None
    detect_enabled: Optional[bool] = None
    person_alert_cooldown_s: Optional[int] = None
    fall_window_s: Optional[int] = None
    alerts: Optional[Dict[str, bool]] = None


class DeepCameraConfig(BaseModel):
    enabled: bool = False
    skill_path: str = ""          # path to DeepCamera clone
    device: str = "auto"          # auto | cpu | cuda | mps | rocm
    model_size: str = "nano"      # nano | small | medium | large
    scan_interval_s: int = 5


# ── Helper ────────────────────────────────────────────────────────────────────

def _safe_camera(c: Dict) -> Dict:
    """Strip internal tracking keys before sending to client."""
    return {k: v for k, v in c.items() if not k.startswith("_")}


# ── Camera CRUD ───────────────────────────────────────────────────────────────

@router.get("")
async def list_cameras(_: str = Depends(require("view_devices"))):
    cameras = load().get("cameras") or []
    return {"cameras": [_safe_camera(c) for c in cameras]}


@router.post("")
async def add_camera(body: CameraIn,
                     _: str = Depends(require("manage_profiles"))):
    if body.source not in ("ha", "rtsp"):
        raise HTTPException(400, "source must be 'ha' or 'rtsp'")
    if body.source == "ha" and not body.entity_id:
        raise HTTPException(400, "entity_id required for HA cameras")
    if body.source == "rtsp" and not body.rtsp_url:
        raise HTTPException(400, "rtsp_url required for RTSP cameras")

    camera = {"id": f"cam_{uuid.uuid4().hex[:10]}", **body.model_dump(),
              "last_detection_ts": 0, "last_classes": []}

    def _add(s):
        s.setdefault("cameras", []).append(camera)
    mutate(_add)
    return {"ok": True, "camera": _safe_camera(camera)}


@router.put("/{camera_id}")
async def update_camera(camera_id: str, body: CameraUpdate,
                        _: str = Depends(require("manage_profiles"))):
    updated = None

    def _upd(s):
        nonlocal updated
        for c in s.get("cameras") or []:
            if c["id"] == camera_id:
                for field, value in body.model_dump(exclude_none=True).items():
                    c[field] = value
                updated = c
    mutate(_upd)
    if updated is None:
        raise HTTPException(404, "Camera not found")
    return {"ok": True, "camera": _safe_camera(updated)}


@router.delete("/{camera_id}")
async def remove_camera(camera_id: str,
                        _: str = Depends(require("manage_profiles"))):
    def _del(s):
        s["cameras"] = [c for c in (s.get("cameras") or []) if c["id"] != camera_id]
    mutate(_del)
    return {"ok": True}


# ── Snapshot ──────────────────────────────────────────────────────────────────

@router.get("/{camera_id}/snapshot")
async def get_snapshot(camera_id: str, _: str = Depends(require("view_devices"))):
    """Return the latest captured JPEG for this camera.

    If no snapshot exists yet, triggers a one-shot capture first.
    """
    from services.deepcamera import SNAP_DIR, capture_frame

    snap = SNAP_DIR / f"{camera_id}.jpg"
    if not snap.exists():
        mem = load()
        camera = next((c for c in (mem.get("cameras") or []) if c["id"] == camera_id), None)
        if camera is None:
            raise HTTPException(404, "Camera not found")
        ok = await capture_frame(camera)
        if not ok or not snap.exists():
            raise HTTPException(503, "Snapshot capture failed — check camera source config")

    return FileResponse(path=str(snap), media_type="image/jpeg",
                        headers={"Cache-Control": "no-store"})


# ── On-demand analysis ────────────────────────────────────────────────────────

@router.post("/{camera_id}/analyze")
async def analyze_now(camera_id: str, _: str = Depends(require("view_devices"))):
    """Capture a fresh frame and run YOLO detection immediately."""
    from services.deepcamera import analyze_camera

    mem = load()
    camera = next((c for c in (mem.get("cameras") or []) if c["id"] == camera_id), None)
    if camera is None:
        raise HTTPException(404, "Camera not found")
    return await analyze_camera(camera)


# ── Detection log ─────────────────────────────────────────────────────────────

@router.get("/detections/recent")
async def recent_detections(limit: int = 100, camera_id: Optional[str] = None,
                             _: str = Depends(require("view_devices"))):
    dets = load().get("camera_detections") or []
    if camera_id:
        dets = [d for d in dets if d.get("camera_id") == camera_id]
    return {"detections": list(reversed(dets[-limit:]))}


# ── DeepCamera config & status ────────────────────────────────────────────────

@router.get("/deepcamera/status")
async def deepcamera_status(_: str = Depends(require("view_devices"))):
    from services.deepcamera import skill_status
    return skill_status()


@router.post("/deepcamera/config")
async def save_deepcamera_config(body: DeepCameraConfig,
                                 _: str = Depends(require("configure_integrations"))):
    if body.device not in ("auto", "cpu", "cuda", "mps", "rocm"):
        raise HTTPException(400, f"Unknown device: {body.device}")
    if body.model_size not in ("nano", "small", "medium", "large"):
        raise HTTPException(400, f"Unknown model_size: {body.model_size}")

    def _save(s):
        s["deepcamera"] = body.model_dump()
    mutate(_save)
    return {"ok": True, "config": body.model_dump()}


@router.post("/deepcamera/test")
async def test_deepcamera(body: DeepCameraConfig,
                          _: str = Depends(require("configure_integrations"))):
    """Test whether the skill path is valid and the subprocess can start."""
    from services.deepcamera import _find_detect_script, start_skill
    import asyncio

    path = body.skill_path.strip()
    if not path:
        raise HTTPException(400, "skill_path is required")

    script = _find_detect_script(path)
    if script is None:
        return {
            "ok": False,
            "error": (f"detect.py not found under '{path}'. "
                      "Expected: skills/detection/yolo-detection-2026/scripts/detect.py"),
        }

    proc = await asyncio.to_thread(
        start_skill, path, body.model_size, body.device
    )
    if proc is None:
        return {"ok": False, "error": "Skill process failed to start (check python3 + ultralytics deps)"}

    # Stop the test process immediately.
    try:
        proc.stdin.write(b'{"command":"stop"}\n')
        proc.stdin.flush()
        proc.wait(timeout=5)
    except Exception:
        proc.kill()

    return {"ok": True, "script": str(script), "message": "Skill started and responded successfully"}


# ── Webhook receiver (Aegis push mode) ───────────────────────────────────────

@router.post("/webhook")
async def deepcamera_webhook(request: Request,
                             _: str = Depends(require("view_devices"))):
    """Receive detection events pushed by an external DeepCamera/Aegis instance.

    Aegis should be configured with webhook_url = http://brixby.local:8000/api/cameras/webhook
    and the X-Authorization: Bearer <token> header.
    """
    from services.deepcamera import handle_webhook_event
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(400, "Invalid JSON body")
    return await handle_webhook_event(body)
