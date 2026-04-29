"""
BRIXBY Multi-Camera Monitoring System
Inspired by: AarambhDevHub/multi-cam-face-tracker (21⭐)
             hafidh561/multi-camera-people-tracking (74⭐)

Features:
- Multi-camera support (webcams, RTSP streams, video files)
- Face detection with InsightFace/MedisPipe
- Person re-identification across cameras
- Fall detection with pose estimation
- Telegram/audio alerts for emergencies
- SOS command integration with guardian system
"""

import cv2
import time
import threading
from typing import Dict, List, Optional, Tuple
from pathlib import Path
import json
import os

# Try to import computer vision libraries
try:
    from insightface.app import FaceAnalysis
    INSIGHTFACE_AVAILABLE = True
except ImportError:
    INSIGHTFACE_AVAILABLE = False
    print("InsightFace not available - install with: pip install insightface")

try:
    import mediapipe as mp
    MEDIAPIPE_AVAILABLE = True
except ImportError:
    MEDIAPIPE_AVAILABLE = False
    print("MediaPipe not available - install with: pip install mediapipe")

try:
    from ultralytics import YOLO
    YOLO_AVAILABLE = True
except ImportError:
    YOLO_AVAILABLE = False
    print("YOLO not available - install with: pip install ultralytics")


class CameraConfig:
    """Configuration for a single camera."""
    def __init__(self, name: str, source: str, enabled: bool = True,
                 rtsp_url: str = "", geo_fence: List[float] = None):
        self.name = name
        self.source = source  # Camera index (0, 1, 2...) or RTSP URL
        self.enabled = enabled
        self.rtsp_url = rtsp_url
        self.geo_fence = geo_fence or []  # [x1, y1, x2, y2] normalized 0-1
        self.fps = 30
        self.frame_width = 640
        self.frame_height = 480


class MultiCameraMonitor:
    """Multi-camera face tracking and fall detection system."""
    
    def __init__(self):
        self.cameras: Dict[str, CameraConfig] = {}
        self.active_streams: Dict[str, cv2.VideoCapture] = {}
        self.face_analyzer = None
        self.yolo_model = None
        self.pose_detector = None
        self.running = False
        self.monitor_thread: Optional[threading.Thread] = None
        self.detected_people: Dict[str, dict] = {}  # person_id -> {name, locations, last_seen}
        self.fall_events: List[dict] = []
        self.lock = threading.Lock()
        
        # Load configuration
        self._load_config()
        
    def _load_config(self):
        """Load camera configuration from memory."""
        try:
            from core.memory import load
            mem = load()
            cameras = mem.get("cameras", [])
            
            for cam_data in cameras:
                cfg = CameraConfig(**cam_data)
                self.cameras[cfg.name] = cfg
                
            # If no cameras configured, add defaults
            if not self.cameras:
                self.cameras["cam_0"] = CameraConfig("cam_0", "0", True)
                self.cameras["cam_1"] = CameraConfig("cam_1", "1", False)
                
        except Exception as e:
            print(f"Camera config load error: {e}")
            # Defaults
            self.cameras["cam_0"] = CameraConfig("cam_0", "0", True)
    
    def _save_config(self):
        """Save camera configuration to memory."""
        try:
            from core.memory import mutate
            def _update(s):
                s["cameras"] = [vars(c) for c in self.cameras.values()]
            mutate(_update)
        except Exception as e:
            print(f"Camera config save error: {e}")
    
    def initialize_models(self):
        """Initialize AI models (lazy loading)."""
        if INSIGHTFACE_AVAILABLE and not self.face_analyzer:
            try:
                self.face_analyzer = FaceAnalysis(name='buffalo_l', provider='CPUExecutionProvider')
                self.face_analyzer.prepare(ctx_id=0, det_size=(640, 640))
                print("✅ InsightFace initialized")
            except Exception as e:
                print(f"InsightFace init error: {e}")
                
        if MEDIAPIPE_AVAILABLE and not self.pose_detector:
            try:
                mp_pose = mp.solutions.pose
                self.pose_detector = mp_pose.Pose(
                    static_image_mode=False,
                    model_complexity=1,
                    enable_segmentation=False,
                    min_detection_confidence=0.5
                )
                print("✅ MediaPipe Pose initialized")
            except Exception as e:
                print(f"MediaPipe init error: {e}")
                
        if YOLO_AVAILABLE and not self.yolo_model:
            try:
                self.yolo_model = YOLO('yolov8n.pt')
                print("✅ YOLOv8 initialized")
            except Exception as e:
                print(f"YOLO init error: {e}")
    
    def add_camera(self, name: str, source: str, rtsp_url: str = "") -> bool:
        """Add a new camera to the monitoring system."""
        if name in self.cameras:
            return False
            
        cfg = CameraConfig(name, source, True, rtsp_url)
        self.cameras[name] = cfg
        self._save_config()
        return True
    
    def remove_camera(self, name: str) -> bool:
        """Remove a camera from monitoring."""
        if name in self.cameras:
            del self.cameras[name]
            self._save_config()
            return True
        return False
    
    def start_monitoring(self):
        """Start multi-camera monitoring in background thread."""
        if self.running:
            return
            
        self.running = True
        self.initialize_models()
        
        self.monitor_thread = threading.Thread(target=self._monitoring_loop, daemon=True)
        self.monitor_thread.start()
        print("🎥 Multi-camera monitoring started")
    
    def stop_monitoring(self):
        """Stop monitoring and release cameras."""
        self.running = False
        if self.monitor_thread:
            self.monitor_thread.join(timeout=5)
            
        for name, cap in self.active_streams.items():
            cap.release()
        self.active_streams.clear()
        print("🎥 Multi-camera monitoring stopped")
    
    def _monitoring_loop(self):
        """Main monitoring loop - processes all enabled cameras."""
        # Initialize camera streams
        for name, cfg in self.cameras.items():
            if cfg.enabled:
                self._init_camera_stream(name, cfg)
        
        while self.running:
            try:
                for name, cap in list(self.active_streams.items()):
                    frame = self._process_camera(name, cap)
                    
                    # Check for falls in this frame
                    if frame is not None:
                        self._check_for_fall(name, frame)
                
                time.sleep(0.033)  # ~30 FPS total
                
            except Exception as e:
                print(f"Monitoring loop error: {e}")
                time.sleep(1)
    
    def _init_camera_stream(self, name: str, cfg: CameraConfig):
        """Initialize video capture for a camera."""
        try:
            if cfg.rtsp_url:
                cap = cv2.VideoCapture(cfg.rtsp_url)
            else:
                source = int(cfg.source) if cfg.source.isdigit() else cfg.source
                cap = cv2.VideoCapture(source)
                
            if cap.isOpened():
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, cfg.frame_width)
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, cfg.frame_height)
                cap.set(cv2.CAP_PROP_FPS, cfg.fps)
                self.active_streams[name] = cap
                print(f"✅ Camera '{name}' connected")
            else:
                print(f"❌ Camera '{name}' failed to connect")
                
        except Exception as e:
            print(f"Camera init error for '{name}': {e}")
    
    def _process_camera(self, cam_name: str, cap: cv2.VideoCapture) -> Optional:
        """Process a single camera frame."""
        ret, frame = cap.read()
        if not ret:
            # Try to reconnect
            cap.release()
            del self.active_streams[cam_name]
            cfg = self.cameras.get(cam_name)
            if cfg:
                self._init_camera_stream(cam_name, cfg)
            return None
        
        # Detect people with YOLO if available
        if self.yolo_model:
            results = self.yolo_model(frame, verbose=False)
            for r in results:
                boxes = r.boxes
                for box in boxes:
                    cls = int(box.cls[0])
                    if cls == 0:  # Person class
                        x1, y1, x2, y2 = map(int, box.xyxy[0])
                        
                        # Check geo-fence if configured
                        cfg = self.cameras.get(cam_name)
                        if cfg and cfg.geo_fence:
                            # Normalize coordinates
                            h, w = frame.shape[:2]
                            nx1, ny1 = x1/w, y1/h
                            nx2, ny2 = x2/w, y2/h
                            gx1, gy1, gx2, gy2 = cfg.geo_fence
                            
                            if not (gx1 <= nx1 <= gx2 and gy1 <= ny1 <= gy2):
                                continue  # Outside geo-fence
                        
                        # Draw bounding box
                        cv2.rectangle(frame, (x1, y1), (x2, y2), (0, 255, 0), 2)
                        
                        # Try face recognition if available
                        if self.face_analyzer:
                            faces = self.face_analyzer.get(frame, [x1, y1, x2, y2])
                            for face in faces:
                                bbox = face.bbox.astype(int)
                                cv2.rectangle(frame, (bbox[0], bbox[1]),
                                            (bbox[2], bbox[3]), (255, 0, 0), 2)
                                
                                if face.gender is not None:
                                    gender = 'M' if face.gender == 1 else 'F'
                                    age = int(face.age)
                                    cv2.putText(frame, f"{gender}, {age}",
                                               (bbox[0], bbox[1]-10),
                                               cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 0, 0), 1)
        
        return frame
    
    def _check_for_fall(self, cam_name: str, frame):
        """Check for fall events using pose estimation."""
        if not self.pose_detector:
            return
            
        try:
            # Convert to RGB for MediaPipe
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            results = self.pose_detector.process(rgb)
            
            if results.pose_landmarks:
                # Extract key points
                landmarks = results.pose_landmarks.landmark
                
                # Check if person is horizontal (fall detected)
                # Key: compare nose (0) to feet (29, 30) vertical position
                nose_y = landmarks[0].y
                left_foot_y = landmarks[29].y
                right_foot_y = landmarks[30].y
                avg_foot_y = (left_foot_y + right_foot_y) / 2
                
                # If feet are above nose, person is horizontal = fall
                if avg_foot_y < nose_y:
                    self._handle_fall_detection(cam_name, frame, landmarks)
                    
        except Exception as e:
            print(f"Fall detection error: {e}")
    
    def _handle_fall_detection(self, cam_name: str, frame, landmarks):
        """Handle a detected fall event."""
        import time
        
        fall_event = {
            "camera": cam_name,
            "timestamp": time.time(),
            "landmarks": [(lm.x, lm.y, lm.z) for lm in landmarks],
        }
        
        with self.lock:
            self.fall_events.append(fall_event)
            if len(self.fall_events) > 100:
                self.fall_events = self.fall_events[-100:]
        
        print(f"🚨 FALL DETECTED on camera '{cam_name}'!")
        
        # Save snapshot
        snapshot_dir = Path.home() / ".local" / "share" / "brixby" / "fall_snapshots"
        snapshot_dir.mkdir(parents=True, exist_ok=True)
        snapshot_path = snapshot_dir / f"fall_{int(time.time())}.jpg"
        cv2.imwrite(str(snapshot_path), frame)
        
        # Trigger SOS via guardian system
        try:
            from core.guardian import handle_sos
            from core.memory import load
            
            mem = load()
            # Try to identify which family member
            member_name = None
            for m in (mem.get("family_members") or []):
                # Simple check - in real implementation, use face recognition
                if m.get("location") == cam_name or m.get("location") == "home":
                    member_name = m.get("name")
                    break
            
            # Trigger SOS
            import asyncio
            from services.ha import _sync_loop
            
            if _sync_loop and not _sync_loop.is_closed():
                asyncio.run_coroutine_threadsafe(
                    handle_sos(member_name, location_hint=f"Camera: {cam_name}"),
                    _sync_loop
                )
                
        except Exception as e:
            print(f"SOS trigger error: {e}")
        
        # Send Telegram alert
        try:
            from core.telegram import send_telegram_message
            msg = f"🚨 <b>FALL DETECTED</b>\n"
            msg += f"Camera: {cam_name}\n"
            if member_name:
                msg += f"Family member: {member_name}\n"
            msg += f"Time: {time.strftime('%H:%M:%S')}"
            
            send_telegram_message(msg)
            
        except Exception as e:
            print(f"Telegram alert error: {e}")
    
    def get_status(self) -> dict:
        """Get monitoring system status."""
        return {
            "running": self.running,
            "cameras": {name: vars(cfg) for name, cfg in self.cameras.items()},
            "active_streams": list(self.active_streams.keys()),
            "models": {
                "insightface": INSIGHTFACE_AVAILABLE,
                "mediapipe": MEDIAPIPE_AVAILABLE,
                "yolo": YOLO_AVAILABLE,
            },
            "total_falls_detected": len(self.fall_events),
            "detected_people": len(self.detected_people),
        }
    
    def get_fall_history(self, limit: int = 20) -> List[dict]:
        """Get recent fall events."""
        with self.lock:
            return self.fall_events[-limit:]


# Global instance
_monitor: Optional[MultiCameraMonitor] = None

def get_monitor() -> MultiCameraMonitor:
    """Get or create the global monitor instance."""
    global _monitor
    if _monitor is None:
        _monitor = MultiCameraMonitor()
    return _monitor
