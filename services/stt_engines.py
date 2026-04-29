"""Speech-to-text + wake-word engine scaffold for BRIXBY.

Three engines, pluggable like the TTS layer:

1. **openwakeword** — detects a configured wake phrase, tiny models, runs
   continuously. Hand-off to an STT engine for the actual command.
2. **VOSK** — full offline STT, small downloadable models.
3. **faster-whisper** — higher-quality offline STT, heavier models.

Today this module provides:
- Engine availability introspection (imports succeed? binary present?).
- Model catalog for Vosk + Whisper (with download URLs).
- `download_model()` for pulling a model to `.brixby_data/stt_models/<engine>/`.
- `transcribe_wav(engine, model_id, wav_path)` — used by a test endpoint.

The always-listening loop (microphone → wake-word → STT → chat) is NOT
started here; it requires hardware and belongs in a separate service
launched by `start.sh` when a mic is present.
"""
from __future__ import annotations

import os
import shutil
import tarfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

import httpx

from core.config import settings


# ---------- Data shapes ----------

@dataclass
class SttModel:
    id: str
    name: str
    language: str = ""
    size_mb: float = 0.0
    download_url: str = ""
    installed: bool = False
    engine: str = ""


@dataclass
class SttEngine:
    id: str
    name: str
    available: bool
    reason: str = ""
    supports_wake_word: bool = False
    supports_stt: bool = False
    models: List[SttModel] = field(default_factory=list)


# ---------- VOSK catalog (smaller models suitable for Pi / mini-PC) ----------
# Source: https://alphacephei.com/vosk/models
VOSK_MODELS: List[Dict] = [
    {"id": "vosk-model-small-en-us-0.15",  "name": "English (US, small)",  "lang": "en", "size_mb": 40,
     "url": "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip"},
    {"id": "vosk-model-en-us-0.22-lgraph", "name": "English (US, medium)", "lang": "en", "size_mb": 128,
     "url": "https://alphacephei.com/vosk/models/vosk-model-en-us-0.22-lgraph.zip"},
    {"id": "vosk-model-small-en-gb-0.15",  "name": "English (GB, small)",  "lang": "en_GB", "size_mb": 87,
     "url": "https://alphacephei.com/vosk/models/vosk-model-small-en-gb-0.15.zip"},
]

# ---------- faster-whisper model catalog ----------
# Actual downloads are handled by faster-whisper's built-in HF fetch; we just
# list the names so the UI can show "install/downloaded".
WHISPER_MODELS: List[Dict] = [
    {"id": "tiny.en",   "name": "tiny.en",   "lang": "en", "size_mb": 39},
    {"id": "base.en",   "name": "base.en",   "lang": "en", "size_mb": 74},
    {"id": "small.en",  "name": "small.en",  "lang": "en", "size_mb": 244},
    {"id": "medium.en", "name": "medium.en", "lang": "en", "size_mb": 769},
]

# ---------- openwakeword catalog (a few built-in wake words) ----------
OPENWW_MODELS: List[Dict] = [
    {"id": "alexa",       "name": "alexa",       "lang": "en", "size_mb": 1},
    {"id": "hey_jarvis",  "name": "hey jarvis",  "lang": "en", "size_mb": 1},
    {"id": "hey_mycroft", "name": "hey mycroft", "lang": "en", "size_mb": 1},
    # For a custom "Hey BRIXBY" phrase, users can train one at
    # https://github.com/dscripka/openWakeWord and drop the .onnx into
    # .brixby_data/stt_models/openwakeword/
]


def _stt_dir(engine: str) -> Path:
    d = settings.data_dir / "stt_models" / engine
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---------- Availability checks ----------

def _check_import(mod: str) -> Optional[str]:
    try:
        __import__(mod)
        return None
    except ImportError as e:
        return str(e)


def _vosk_installed(model_id: str) -> bool:
    return (_stt_dir("vosk") / model_id).is_dir()


def _whisper_installed(model_id: str) -> bool:
    # faster-whisper caches under ~/.cache/huggingface by default; we mark a
    # sentinel file in the engine dir when we've triggered a download.
    return (_stt_dir("faster-whisper") / f"{model_id}.sentinel").exists()


def _openww_installed(model_id: str) -> bool:
    return (_stt_dir("openwakeword") / f"{model_id}.onnx").exists()


# ---------- Public listing ----------

def list_engines() -> List[SttEngine]:
    engines: List[SttEngine] = []

    ww_err = _check_import("openwakeword")
    ww_models = [SttModel(id=m["id"], name=m["name"], language=m["lang"],
                          size_mb=m["size_mb"], engine="openwakeword",
                          installed=_openww_installed(m["id"]))
                 for m in OPENWW_MODELS]
    engines.append(SttEngine(
        id="openwakeword", name="openWakeWord (wake-word only)",
        available=ww_err is None, reason=ww_err or "",
        supports_wake_word=True, supports_stt=False, models=ww_models,
    ))

    vosk_err = _check_import("vosk")
    vosk_models = [SttModel(id=m["id"], name=m["name"], language=m["lang"],
                            size_mb=m["size_mb"], engine="vosk",
                            download_url=m["url"],
                            installed=_vosk_installed(m["id"]))
                   for m in VOSK_MODELS]
    engines.append(SttEngine(
        id="vosk", name="VOSK (offline STT)",
        available=vosk_err is None, reason=vosk_err or "",
        supports_wake_word=False, supports_stt=True, models=vosk_models,
    ))

    fw_err = _check_import("faster_whisper")
    fw_models = [SttModel(id=m["id"], name=m["name"], language=m["lang"],
                          size_mb=m["size_mb"], engine="faster-whisper",
                          installed=_whisper_installed(m["id"]))
                 for m in WHISPER_MODELS]
    engines.append(SttEngine(
        id="faster-whisper", name="faster-whisper (offline STT, high quality)",
        available=fw_err is None, reason=fw_err or "",
        supports_wake_word=False, supports_stt=True, models=fw_models,
    ))

    return engines


# ---------- Downloads ----------

async def download_model(engine: str, model_id: str) -> Dict:
    if engine == "vosk":
        meta = next((m for m in VOSK_MODELS if m["id"] == model_id), None)
        if not meta:
            return {"ok": False, "error": f"unknown vosk model {model_id}"}
        if _vosk_installed(model_id):
            return {"ok": True, "already_installed": True}
        return await _download_vosk(meta)

    if engine == "faster-whisper":
        meta = next((m for m in WHISPER_MODELS if m["id"] == model_id), None)
        if not meta:
            return {"ok": False, "error": f"unknown whisper model {model_id}"}
        if _whisper_installed(model_id):
            return {"ok": True, "already_installed": True}
        return await _download_whisper(model_id)

    if engine == "openwakeword":
        # openwakeword ships its built-in models with the pip package; nothing
        # to download.  Custom .onnx files should be dropped in stt_models/openwakeword/.
        return {"ok": True, "builtin": True,
                "note": "openWakeWord built-in models load from the installed package."}

    return {"ok": False, "error": f"unknown engine {engine}"}


async def _download_vosk(meta: Dict) -> Dict:
    target_dir = _stt_dir("vosk")
    zip_path = target_dir / f"{meta['id']}.zip"
    try:
        async with httpx.AsyncClient(timeout=None, follow_redirects=True) as c:
            async with c.stream("GET", meta["url"]) as resp:
                if resp.status_code != 200:
                    return {"ok": False, "error": f"HTTP {resp.status_code}"}
                with open(zip_path, "wb") as f:
                    async for chunk in resp.aiter_bytes(1 << 16):
                        f.write(chunk)
        with zipfile.ZipFile(zip_path) as zf:
            zf.extractall(target_dir)
        try:
            zip_path.unlink()
        except OSError:
            pass
        return {"ok": True, "model_id": meta["id"],
                "path": str(target_dir / meta["id"])}
    except Exception as e:
        return {"ok": False, "error": str(e)}


async def _download_whisper(model_id: str) -> Dict:
    # faster-whisper will pull the model from HF on first WhisperModel() call.
    # We do it here synchronously and drop a sentinel so the UI can show it.
    try:
        from faster_whisper import WhisperModel  # type: ignore
        import asyncio
        def _load():
            m = WhisperModel(model_id, device="cpu", compute_type="int8")
            del m
        await asyncio.to_thread(_load)
        (_stt_dir("faster-whisper") / f"{model_id}.sentinel").write_text("ok")
        return {"ok": True, "model_id": model_id}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ---------- Config ----------

def get_config() -> Dict:
    from core.memory import load
    return load().get("stt", {}) or {"engine": "vosk", "wake_word": "brixby", "model_id": None}


def set_config(engine: Optional[str] = None, wake_word: Optional[str] = None,
               model_id: Optional[str] = None) -> Dict:
    from core.memory import mutate
    def _set(s):
        cfg = s.setdefault("stt", {})
        if engine is not None:
            cfg["engine"] = engine
        if wake_word is not None:
            cfg["wake_word"] = wake_word
        if model_id is not None:
            cfg["model_id"] = model_id
    mutate(_set)
    return get_config()


# ---------- Test transcription ----------

async def transcribe_wav(engine: str, model_id: str, wav_path: Path) -> Dict:
    if engine == "vosk":
        if not _vosk_installed(model_id):
            return {"ok": False, "error": f"Model {model_id} not downloaded yet."}
        try:
            import wave
            import json as _json
            from vosk import KaldiRecognizer, Model  # type: ignore
            model = Model(str(_stt_dir("vosk") / model_id))
            with wave.open(str(wav_path), "rb") as wf:
                rec = KaldiRecognizer(model, wf.getframerate())
                text = []
                while True:
                    data = wf.readframes(4000)
                    if not data:
                        break
                    if rec.AcceptWaveform(data):
                        text.append(_json.loads(rec.Result()).get("text", ""))
                text.append(_json.loads(rec.FinalResult()).get("text", ""))
            return {"ok": True, "text": " ".join(t for t in text if t).strip()}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    if engine == "faster-whisper":
        try:
            from faster_whisper import WhisperModel  # type: ignore
            import asyncio
            def _run():
                m = WhisperModel(model_id, device="cpu", compute_type="int8")
                segs, _info = m.transcribe(str(wav_path), beam_size=1)
                return " ".join(seg.text for seg in segs).strip()
            text = await asyncio.to_thread(_run)
            return {"ok": True, "text": text}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    return {"ok": False, "error": f"Transcription via {engine} not implemented."}
