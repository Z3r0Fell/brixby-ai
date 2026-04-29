"""Multi-engine TTS abstraction for BRIXBY.

Supports three engines, all local, all offline:

1. **pyttsx3** (SAPI / NSSpeechSynthesizer / espeak wrapper) — always the
   fallback; uses whatever voices the OS ships with.
2. **espeak-ng** — direct `espeak-ng` CLI; huge voice catalog built in
   (hundreds of languages + variants).  No download needed, just pick one.
3. **piper** — neural TTS from Rhasspy.  High quality, offline, individual
   voice models downloadable from HuggingFace.  Voices live in
   `${BRIXBY_DATA}/piper_voices/<voice>.onnx` + `.onnx.json`.

All engines share a common interface: `list_voices`, `speak_to_file`, and
the module-level helpers `speak_async`, `preview`, `download_voice`.
"""
from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

import httpx

from core.config import settings
from core.memory import load, mutate


# ---------- Data shapes ----------

@dataclass
class VoiceInfo:
    id: str
    name: str
    language: str = ""
    gender: str = ""
    engine: str = ""
    installed: bool = True
    download_url: str = ""
    size_mb: float = 0.0
    sample_url: str = ""


@dataclass
class EngineInfo:
    id: str
    name: str
    available: bool
    reason: str = ""
    supports_download: bool = False
    voices: List[VoiceInfo] = field(default_factory=list)


# ---------- Piper catalog ----------
# Curated list — users can still download any voice by ID from the Piper repo.
# Source: https://github.com/rhasspy/piper/blob/master/VOICES.md
PIPER_CATALOG_URL = (
    "https://huggingface.co/rhasspy/piper-voices/resolve/main/{rel}"
)
PIPER_VOICES: List[Dict] = [
    {"id": "en_US-amy-medium",      "name": "Amy (US, medium)",      "lang": "en_US", "gender": "female", "size_mb": 63, "rel": "en/en_US/amy/medium/en_US-amy-medium"},
    {"id": "en_US-ryan-high",       "name": "Ryan (US, high)",       "lang": "en_US", "gender": "male",   "size_mb": 114, "rel": "en/en_US/ryan/high/en_US-ryan-high"},
    {"id": "en_US-lessac-medium",   "name": "Lessac (US, medium)",   "lang": "en_US", "gender": "male",   "size_mb": 63, "rel": "en/en_US/lessac/medium/en_US-lessac-medium"},
    {"id": "en_US-kathleen-low",    "name": "Kathleen (US, low)",    "lang": "en_US", "gender": "female", "size_mb": 28, "rel": "en/en_US/kathleen/low/en_US-kathleen-low"},
    {"id": "en_US-joe-medium",      "name": "Joe (US, medium)",      "lang": "en_US", "gender": "male",   "size_mb": 63, "rel": "en/en_US/joe/medium/en_US-joe-medium"},
    {"id": "en_GB-alan-medium",     "name": "Alan (GB, medium)",     "lang": "en_GB", "gender": "male",   "size_mb": 63, "rel": "en/en_GB/alan/medium/en_GB-alan-medium"},
    {"id": "en_GB-jenny_dioco-medium", "name": "Jenny (GB, medium)", "lang": "en_GB", "gender": "female", "size_mb": 63, "rel": "en/en_GB/jenny_dioco/medium/en_GB-jenny_dioco-medium"},
]


def _piper_dir() -> Path:
    d = settings.data_dir / "piper_voices"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _piper_installed(voice_id: str) -> bool:
    d = _piper_dir()
    return (d / f"{voice_id}.onnx").exists() and (d / f"{voice_id}.onnx.json").exists()


def _piper_binary() -> Optional[str]:
    return shutil.which("piper")


def _espeak_binary() -> Optional[str]:
    return shutil.which("espeak-ng") or shutil.which("espeak")


# ---------- Engine: pyttsx3 ----------

_pyttsx3_local = threading.local()
_pyttsx3_disabled = False
_pyttsx3_reason = ""


def _pyttsx3_engine():
    global _pyttsx3_disabled, _pyttsx3_reason
    if _pyttsx3_disabled:
        return None
    if hasattr(_pyttsx3_local, "engine"):
        return _pyttsx3_local.engine
    try:
        import pyttsx3  # type: ignore
        eng = pyttsx3.init()
        _pyttsx3_local.engine = eng
        return eng
    except Exception as e:
        _pyttsx3_disabled = True
        _pyttsx3_reason = str(e)
        return None


def _pyttsx3_voices() -> List[VoiceInfo]:
    eng = _pyttsx3_engine()
    if eng is None:
        return []
    try:
        return [
            VoiceInfo(
                id=v.id, name=v.name or v.id,
                language=",".join(getattr(v, "languages", []) or []) or "",
                gender=getattr(v, "gender", "") or "",
                engine="pyttsx3", installed=True,
            )
            for v in eng.getProperty("voices")
        ]
    except Exception:
        return []


def _pyttsx3_speak(text: str, voice_id: Optional[str], rate: int, volume: float) -> bool:
    eng = _pyttsx3_engine()
    if eng is None:
        return False
    try:
        if voice_id:
            eng.setProperty("voice", voice_id)
        eng.setProperty("rate", rate)
        eng.setProperty("volume", volume)
        eng.say(text)
        eng.runAndWait()
        return True
    except Exception as e:
        print(f"pyttsx3 runtime: {e}")
        return False


def _pyttsx3_to_wav(text: str, voice_id: Optional[str], path: Path) -> bool:
    eng = _pyttsx3_engine()
    if eng is None:
        return False
    try:
        if voice_id:
            eng.setProperty("voice", voice_id)
        eng.save_to_file(text, str(path))
        eng.runAndWait()
        return path.exists() and path.stat().st_size > 0
    except Exception as e:
        print(f"pyttsx3 to_wav: {e}")
        return False


# ---------- Engine: espeak-ng ----------

def _espeak_voices() -> List[VoiceInfo]:
    bin_ = _espeak_binary()
    if not bin_:
        return []
    try:
        r = subprocess.run([bin_, "--voices"], capture_output=True, text=True, timeout=5)
    except Exception:
        return []
    voices = []
    for line in r.stdout.splitlines()[1:]:  # First line is header.
        parts = line.split()
        if len(parts) < 4:
            continue
        # Columns: Pty Language Age/Gender VoiceName File Other
        lang = parts[1]
        gender = parts[2]
        name = parts[3]
        voices.append(VoiceInfo(
            id=name, name=name, language=lang, gender=gender,
            engine="espeak-ng", installed=True,
        ))
    return voices


def _espeak_speak(text: str, voice_id: Optional[str], rate: int, volume: float) -> bool:
    bin_ = _espeak_binary()
    if not bin_:
        return False
    cmd = [bin_, "-s", str(rate)]
    if voice_id:
        cmd += ["-v", voice_id]
    # espeak volume range is 0-200 (default 100).  Map 0.0-1.0 → 0-200.
    cmd += ["-a", str(int(volume * 200))]
    cmd += [text]
    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except Exception:
        return False


def _espeak_to_wav(text: str, voice_id: Optional[str], path: Path) -> bool:
    bin_ = _espeak_binary()
    if not bin_:
        return False
    cmd = [bin_, "-w", str(path)]
    if voice_id:
        cmd += ["-v", voice_id]
    cmd += [text]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=30)
        return r.returncode == 0 and path.exists() and path.stat().st_size > 0
    except Exception:
        return False


# ---------- Engine: piper ----------

def _piper_voices() -> List[VoiceInfo]:
    out = []
    for v in PIPER_VOICES:
        out.append(VoiceInfo(
            id=v["id"], name=v["name"], language=v["lang"], gender=v["gender"],
            engine="piper", installed=_piper_installed(v["id"]),
            download_url=PIPER_CATALOG_URL.format(rel=v["rel"] + ".onnx"),
            size_mb=float(v["size_mb"]),
        ))
    return out


async def download_piper_voice(voice_id: str) -> Dict:
    """Download the .onnx + .onnx.json for a Piper voice to BRIXBY_DATA."""
    meta = next((v for v in PIPER_VOICES if v["id"] == voice_id), None)
    if not meta:
        return {"ok": False, "error": f"Unknown Piper voice: {voice_id}"}
    if _piper_installed(voice_id):
        return {"ok": True, "already_installed": True, "voice_id": voice_id}

    d = _piper_dir()
    urls = {
        d / f"{voice_id}.onnx":       PIPER_CATALOG_URL.format(rel=meta["rel"] + ".onnx"),
        d / f"{voice_id}.onnx.json":  PIPER_CATALOG_URL.format(rel=meta["rel"] + ".onnx.json"),
    }
    async with httpx.AsyncClient(timeout=None, follow_redirects=True) as c:
        for dest, url in urls.items():
            try:
                async with c.stream("GET", url) as resp:
                    if resp.status_code != 200:
                        return {"ok": False, "error": f"HTTP {resp.status_code} for {url}"}
                    with open(dest, "wb") as f:
                        async for chunk in resp.aiter_bytes(1 << 16):
                            f.write(chunk)
            except Exception as e:
                return {"ok": False, "error": str(e)}
    return {"ok": True, "voice_id": voice_id,
            "path": str(d / f"{voice_id}.onnx")}


def _piper_to_wav(text: str, voice_id: str, path: Path) -> bool:
    bin_ = _piper_binary()
    if not bin_:
        return False
    if not _piper_installed(voice_id):
        return False
    model = _piper_dir() / f"{voice_id}.onnx"
    try:
        proc = subprocess.run(
            [bin_, "--model", str(model), "--output_file", str(path)],
            input=text, capture_output=True, text=True, timeout=60,
        )
        return proc.returncode == 0 and path.exists() and path.stat().st_size > 0
    except Exception as e:
        print(f"piper to_wav: {e}")
        return False


def _piper_speak_blocking(text: str, voice_id: str) -> bool:
    """Render to a temp wav, then play it via `aplay` / `paplay` / `afplay`."""
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
        wav = Path(tf.name)
    try:
        if not _piper_to_wav(text, voice_id, wav):
            return False
        for player in ("paplay", "aplay", "afplay"):
            if shutil.which(player):
                try:
                    subprocess.run([player, str(wav)], capture_output=True, timeout=60)
                    return True
                except Exception:
                    continue
        return False
    finally:
        try:
            wav.unlink()
        except OSError:
            pass


# ---------- Public API ----------

def list_engines() -> List[EngineInfo]:
    """Introspect which engines are available on this host + their voices."""
    engines: List[EngineInfo] = []

    # pyttsx3
    if _pyttsx3_engine() is not None:
        engines.append(EngineInfo(
            id="pyttsx3", name="pyttsx3 (OS native)", available=True,
            supports_download=False, voices=_pyttsx3_voices(),
        ))
    else:
        engines.append(EngineInfo(
            id="pyttsx3", name="pyttsx3 (OS native)", available=False,
            reason=_pyttsx3_reason or "pyttsx3 not installed",
        ))

    # espeak-ng
    esp = _espeak_binary()
    if esp:
        engines.append(EngineInfo(
            id="espeak-ng", name="espeak-ng", available=True,
            supports_download=False, voices=_espeak_voices(),
        ))
    else:
        engines.append(EngineInfo(
            id="espeak-ng", name="espeak-ng", available=False,
            reason="espeak-ng not installed (apt install espeak-ng)",
        ))

    # piper
    piper = _piper_binary()
    if piper:
        engines.append(EngineInfo(
            id="piper", name="Piper (neural, downloadable)", available=True,
            supports_download=True, voices=_piper_voices(),
        ))
    else:
        # Still list the catalog so users can see what's available before install.
        engines.append(EngineInfo(
            id="piper", name="Piper (neural, downloadable)", available=False,
            reason="piper binary not installed (pip install piper-tts)",
            supports_download=True, voices=_piper_voices(),
        ))

    return engines


def get_config() -> Dict:
    mem = load()
    v = mem.get("voice", {}) or {}
    return {
        "engine": v.get("engine", "pyttsx3"),
        "voice_id": v.get("voice_id"),
        "rate": v.get("rate", 175),
        "volume": v.get("volume", 0.9),
    }


def set_config(engine: Optional[str] = None, voice_id: Optional[str] = None,
               rate: Optional[int] = None, volume: Optional[float] = None) -> Dict:
    def _set(s):
        v = s.setdefault("voice", {})
        if engine is not None:
            v["engine"] = engine
        if voice_id is not None:
            v["voice_id"] = voice_id
        if rate is not None:
            v["rate"] = int(rate)
        if volume is not None:
            v["volume"] = float(volume)
    mutate(_set)
    return get_config()


def speak(text: str) -> Dict:
    """Blocking speak using the configured engine + voice.  Returns status dict."""
    cfg = get_config()
    engine = cfg["engine"]
    ok = False
    if engine == "pyttsx3":
        ok = _pyttsx3_speak(text, cfg["voice_id"], cfg["rate"], cfg["volume"])
    elif engine == "espeak-ng":
        ok = _espeak_speak(text, cfg["voice_id"], cfg["rate"], cfg["volume"])
    elif engine == "piper":
        if cfg["voice_id"]:
            ok = _piper_speak_blocking(text, cfg["voice_id"])
    return {"ok": ok, "engine": engine, "voice_id": cfg["voice_id"]}


def speak_async(text: str, profile: Optional[str] = None):
    """Fire-and-forget speak on a daemon thread.  `profile` is accepted
    for call-site compatibility but ignored — per-profile voice selection
    is a future feature; today everyone shares the one configured voice."""
    threading.Thread(target=speak, args=(text,), daemon=True).start()


def render_wav(text: str, engine: str, voice_id: Optional[str],
               path: Path) -> bool:
    """Render a preview WAV file using the chosen engine+voice (does not change
    stored config).  Used by /api/voice/preview so the browser can play it."""
    if engine == "pyttsx3":
        return _pyttsx3_to_wav(text, voice_id, path)
    if engine == "espeak-ng":
        return _espeak_to_wav(text, voice_id, path)
    if engine == "piper" and voice_id:
        return _piper_to_wav(text, voice_id, path)
    return False


def status() -> Dict:
    """High-level availability snapshot for the dashboard status card."""
    engines = list_engines()
    any_available = any(e.available for e in engines)
    return {
        "available": any_available,
        "engines": [e.id for e in engines if e.available],
        "current": get_config(),
    }
