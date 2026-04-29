"""DeepCamera integration service.

Manages YOLO 2026 detection skill subprocesses, captures frames from cameras,
processes detection results, and fires BRIXBY events + Telegram alerts.

Protocol: JSONL stdin/stdout as defined by the DeepCamera/Aegis platform.
  - Brixby sends:  {"event":"frame","frame_id":N,"camera_id":"...","frame_path":"...","timestamp":"...","width":W,"height":H}
  - Skill replies: {"event":"detections","frame_id":N,"camera_id":"...","objects":[{"class":"person","confidence":0.92,"bbox":[x1,y1,x2,y2]},...]}
  - Skill signals: {"event":"ready","model":"...","device":"..."} on startup

Two integration modes:
  1. Subprocess — Brixby spawns + manages the YOLO skill process (primary).
  2. Webhook push — DeepCamera/Aegis posts detection events to /api/cameras/webhook (alternate).

Frame sources:
  - ha:   HA camera proxy (/api/camera_proxy/{entity_id})
  - rtsp: ffmpeg single-frame grab from RTSP URL
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Dict, List, Optional

from core.memory import add_event, load, mutate

# Temp dir for camera snapshots served by the dashboard.
SNAP_DIR = Path(tempfile.gettempdir()) / "brixby_cameras"

# Subprocess handle — one shared YOLO skill process for all cameras.
_skill_proc: Optional[subprocess.Popen] = None
_skill_lock: Optional[asyncio.Lock] = None
_frame_counter: int = 0
_running: bool = False

# In-memory state for fall detection tracking.
_person_last_seen: Dict[str, float] = {}   # camera_id → timestamp
_fall_alerted: Dict[str, float] = {}       # camera_id → alert timestamp


# ── Subprocess management ────────────────────────────────────────────────────

def _find_detect_script(skill_path: str) -> Optional[Path]:
    """Locate detect.py inside a DeepCamera clone."""
    root = Path(skill_path).expanduser()
    candidates = [
        root / "skills/detection/yolo-detection-2026/scripts/detect.py",
        root / "scripts/detect.py",
        root / "detect.py",
        root / "src/deepcamera/detect.py",
    ]
    for p in candidates:
        if p.exists():
            return p
    return None


def start_skill(skill_path: str, model_size: str = "nano",
                device: str = "auto") -> Optional[subprocess.Popen]:
    """Spawn the YOLO detection skill subprocess. Returns None on failure."""
    script = _find_detect_script(skill_path)
    if script is None:
        print(f"[DeepCamera] detect.py not found under {skill_path}. "
              "Clone https://github.com/Z3r0Fell/DeepCamera and set the path in Settings.")
        return None

    env = {
        **os.environ,
        "AEGIS_SKILL_ID": "yolo-detection-2026",
        "AEGIS_SKILL_PARAMS": json.dumps({
            "model_size": model_size,
            "confidence": 0.7,
            "device": device,
            "fps": 5,
        }),
        "PYTHONUNBUFFERED": "1",
    }

    try:
        proc = subprocess.Popen(
            ["python3", str(script)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        # Wait up to 15 s for the "ready" event.
        proc.stdout._timeout = None  # type: ignore
        for _ in range(30):
            line = proc.stdout.readline().decode().strip()
            if not line:
                time.sleep(0.5)
                continue
            try:
                msg = json.loads(line)
                if msg.get("event") == "ready":
                    print(f"[DeepCamera] Skill ready — model:{msg.get('model')} "
                          f"device:{msg.get('device')} backend:{msg.get('backend')}")
                    return proc
            except json.JSONDecodeError:
                pass
        print("[DeepCamera] Skill started but didn't emit 'ready'; continuing anyway.")
        return proc
    except FileNotFoundError:
        print("[DeepCamera] python3 not found — skill cannot start.")
    except Exception as e:
        print(f"[DeepCamera] Skill start error: {e}")
    return None


def stop_skill():
    global _skill_proc
    if _skill_proc and _skill_proc.poll() is None:
        try:
            _skill_proc.stdin.write(b'{"command":"stop"}\n')
            _skill_proc.stdin.flush()
            _skill_proc.wait(timeout=5)
        except Exception:
            _skill_proc.kill()
        _skill_proc = None


def _send_frame_sync(proc: subprocess.Popen, frame_path: str,
                     camera_id: str, frame_id: int) -> Optional[Dict]:
    """Blocking: send one frame to the skill and return detections dict."""
    msg = {
        "event": "frame",
        "frame_id": frame_id,
        "camera_id": camera_id,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "frame_path": frame_path,
        "width": 1920,
        "height": 1080,
    }
    try:
        proc.stdin.write((json.dumps(msg) + "\n").encode())
        proc.stdin.flush()
        # Read responses until we get "detections" (skip perf_stats etc.)
        for _ in range(10):
            raw = proc.stdout.readline()
            if not raw:
                break
            line = raw.decode().strip()
            if not line:
                continue
            try:
                result = json.loads(line)
                if result.get("event") == "detections":
                    return result
            except json.JSONDecodeError:
                pass
    except Exception as e:
        print(f"[DeepCamera] Frame send error: {e}")
    return None


# ── Frame capture ────────────────────────────────────────────────────────────

async def capture_ha_frame(entity_id: str, output_path: Path) -> bool:
    """Fetch a snapshot from an HA camera entity via the camera proxy."""
    from services.ha import get_ha
    ha = get_ha()
    if not ha.token:
        return False
    try:
        url = f"{ha.base}/api/camera_proxy/{entity_id}"
        r = await ha.client.get(url, headers=ha._headers(), follow_redirects=True)
        if r.status_code == 200 and r.content:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_bytes(r.content)
            return True
    except Exception as e:
        print(f"[DeepCamera] HA capture error ({entity_id}): {e}")
    return False


async def capture_rtsp_frame(rtsp_url: str, output_path: Path) -> bool:
    """Single-frame grab from an RTSP stream via ffmpeg."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        r = await asyncio.to_thread(
            subprocess.run,
            ["ffmpeg", "-y", "-rtsp_transport", "tcp",
             "-i", rtsp_url, "-frames:v", "1", "-q:v", "2", str(output_path)],
            capture_output=True, timeout=15,
        )
        return r.returncode == 0 and output_path.exists() and output_path.stat().st_size > 0
    except FileNotFoundError:
        print("[DeepCamera] ffmpeg not installed — RTSP capture unavailable.")
    except Exception as e:
        print(f"[DeepCamera] RTSP capture error: {e}")
    return False


async def capture_frame(camera: Dict) -> bool:
    """Capture a frame from whatever source the camera uses."""
    camera_id = camera["id"]
    output_path = SNAP_DIR / f"{camera_id}.jpg"
    source = camera.get("source", "ha")
    if source == "ha":
        return await capture_ha_frame(camera.get("entity_id", ""), output_path)
    if source == "rtsp":
        return await capture_rtsp_frame(camera.get("rtsp_url", ""), output_path)
    return False


# ── Detection processing ──────────────────────────────────────────────────────

async def process_detections(camera: Dict, result: Dict) -> None:
    """Handle YOLO detection results: persist, fire events, send alerts."""
    from core.telegram import send_photo, send_telegram_message

    camera_id = camera["id"]
    camera_name = camera.get("name", camera_id)
    objects = result.get("objects") or []
    now = time.time()
    alerts = camera.get("alerts") or {}

    # Persist rolling detection log.
    def _log(s):
        dets = s.setdefault("camera_detections", [])
        dets.append({
            "id": uuid.uuid4().hex[:8],
            "camera_id": camera_id,
            "camera_name": camera_name,
            "ts": now,
            "objects": [
                {"class": o["class"], "confidence": round(o["confidence"], 3)}
                for o in objects[:20]
            ],
        })
        s["camera_detections"] = dets[-1000:]
    mutate(_log)

    # Update camera last_detection_ts.
    def _upd(s):
        for c in s.get("cameras") or []:
            if c["id"] == camera_id:
                c["last_detection_ts"] = now
                c["last_classes"] = list({o["class"] for o in objects})[:8]
    mutate(_upd)

    if objects:
        add_event("camera_detection", {
            "camera": camera_name,
            "classes": list({o["class"] for o in objects}),
            "person_count": sum(1 for o in objects if o["class"] == "person"),
        })

    persons = [o for o in objects if o["class"] == "person"]
    snap = SNAP_DIR / f"{camera_id}.jpg"

    if persons:
        _person_last_seen[camera_id] = now
        _fall_alerted.pop(camera_id, None)

        # Person-detected Telegram alert (rate-limited).
        cooldown = camera.get("person_alert_cooldown_s", 300)
        last_alert = camera.get("_last_person_alert_ts", 0)
        if alerts.get("person") and (now - last_alert) > cooldown:
            caption = (f"👤 <b>Person detected</b>\nCamera: <b>{camera_name}</b>\n"
                       f"Confidence: {persons[0]['confidence']:.0%}")
            await send_photo(caption=caption,
                             photo_path=str(snap) if snap.exists() else None)
            add_event("person_detected", {"camera": camera_name, "count": len(persons)})

            def _mark(s):
                for c in s.get("cameras") or []:
                    if c["id"] == camera_id:
                        c["_last_person_alert_ts"] = now
            mutate(_mark)
    else:
        # Person absent — check fall window.
        last_seen = _person_last_seen.get(camera_id, 0)
        fall_window = camera.get("fall_window_s", 120)
        already_alerted = camera_id in _fall_alerted
        if (alerts.get("fall") and last_seen > 0
                and (now - last_seen) > fall_window
                and not already_alerted):
            _fall_alerted[camera_id] = now
            gone_min = int((now - last_seen) / 60)
            body = (f"⚠️ <b>Possible fall or collapse</b>\n"
                    f"Camera: <b>{camera_name}</b>\n"
                    f"A person was visible but has not been detected for "
                    f"<b>{gone_min} minutes</b>. Please check immediately.")
            await send_telegram_message(body)
            await send_photo(caption=body,
                             photo_path=str(snap) if snap.exists() else None)
            add_event("fall_suspected", {
                "camera": camera_name,
                "last_person_seen_ago_s": int(now - last_seen),
            })
            try:
                from core.guardian import handle_sos
                await handle_sos(None, f"camera:{camera_name}")
            except Exception:
                pass


# ── On-demand analysis ────────────────────────────────────────────────────────

async def analyze_camera(camera: Dict) -> Dict:
    """Capture + analyze a single camera frame immediately. Returns detection result."""
    global _frame_counter
    ok = await capture_frame(camera)
    if not ok:
        return {"ok": False, "error": "Frame capture failed"}

    if _skill_proc is None or _skill_proc.poll() is not None:
        return {"ok": True, "objects": [], "note": "Skill not running — snapshot captured only"}

    _frame_counter += 1
    snap = SNAP_DIR / f"{camera['id']}.jpg"

    lock = _skill_lock or asyncio.Lock()
    async with lock:
        result = await asyncio.to_thread(
            _send_frame_sync, _skill_proc, str(snap),
            camera["id"], _frame_counter,
        )
    if result:
        await process_detections(camera, result)
        return {"ok": True, **result}
    return {"ok": True, "objects": [], "note": "Skill returned no detections"}


# ── Webhook receiver ──────────────────────────────────────────────────────────

async def handle_webhook_event(body: Dict) -> Dict:
    """Process a detection event pushed by an external DeepCamera/Aegis instance."""
    event = body.get("event")
    camera_id = body.get("camera_id", "external")

    if event == "detections":
        mem = load()
        camera = next(
            (c for c in (mem.get("cameras") or []) if c["id"] == camera_id),
            {"id": camera_id, "name": camera_id, "alerts": {}, "fall_window_s": 120},
        )
        await process_detections(camera, body)
        return {"ok": True, "processed": True}

    # Unknown event — just log it.
    add_event(f"deepcamera_{event}", body)
    return {"ok": True, "processed": False, "note": f"Unhandled event type: {event}"}


# ── Main monitoring loop ──────────────────────────────────────────────────────

async def camera_monitoring_loop() -> None:
    """Continuously capture frames from all enabled cameras and run detection."""
    global _skill_proc, _skill_lock, _frame_counter, _running

    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    _skill_lock = asyncio.Lock()
    _running = True
    print("[DeepCamera] Camera monitoring loop started")

    while _running:
        try:
            mem = load()
            dc_cfg = mem.get("deepcamera") or {}

            if not dc_cfg.get("enabled", False):
                await asyncio.sleep(10)
                continue

            cameras = [
                c for c in (mem.get("cameras") or [])
                if c.get("enabled") and c.get("detect_enabled")
            ]
            if not cameras:
                await asyncio.sleep(10)
                continue

            # (Re)start skill subprocess if needed.
            if _skill_proc is None or _skill_proc.poll() is not None:
                skill_path = dc_cfg.get("skill_path", "").strip()
                if skill_path and Path(skill_path).expanduser().exists():
                    _skill_proc = start_skill(
                        skill_path,
                        model_size=dc_cfg.get("model_size", "nano"),
                        device=dc_cfg.get("device", "auto"),
                    )

            for camera in cameras:
                snap = SNAP_DIR / f"{camera['id']}.jpg"
                ok = await capture_frame(camera)
                if not ok:
                    continue

                if _skill_proc and _skill_proc.poll() is None:
                    _frame_counter += 1
                    async with _skill_lock:
                        result = await asyncio.to_thread(
                            _send_frame_sync, _skill_proc, str(snap),
                            camera["id"], _frame_counter,
                        )
                    if result:
                        await process_detections(camera, result)

                await asyncio.sleep(0.3)  # pace between cameras

            interval = max(1, dc_cfg.get("scan_interval_s", 5))
            await asyncio.sleep(interval)

        except asyncio.CancelledError:
            raise
        except Exception as e:
            print(f"[DeepCamera] Loop error: {e}")
            await asyncio.sleep(10)

    stop_skill()
    print("[DeepCamera] Camera monitoring loop stopped")


def skill_status() -> Dict:
    """Return current skill subprocess status."""
    mem = load()
    dc_cfg = mem.get("deepcamera") or {}
    running = _skill_proc is not None and _skill_proc.poll() is None
    return {
        "enabled": dc_cfg.get("enabled", False),
        "skill_running": running,
        "skill_pid": _skill_proc.pid if running else None,
        "frames_processed": _frame_counter,
        "skill_path": dc_cfg.get("skill_path", ""),
        "model_size": dc_cfg.get("model_size", "nano"),
        "device": dc_cfg.get("device", "auto"),
        "scan_interval_s": dc_cfg.get("scan_interval_s", 5),
    }
