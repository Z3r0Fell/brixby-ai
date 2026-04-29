"""Voice endpoints: commands, TTS, engine/voice management, speaker training."""
import tempfile
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from auth.guard import require, verify_admin
from services import voice_engines

router = APIRouter()


class VoiceCommand(BaseModel):
    text: str


class SpeakRequest(BaseModel):
    text: str


class VoiceConfig(BaseModel):
    engine: Optional[str] = None
    voice_id: Optional[str] = None
    rate: Optional[int] = None
    volume: Optional[float] = None


class PreviewRequest(BaseModel):
    engine: str
    voice_id: Optional[str] = None
    text: str = "Hello, I am BRIXBY. How do I sound?"


class DownloadRequest(BaseModel):
    voice_id: str


@router.post("/command")
async def voice_command(cmd: VoiceCommand, profile: str = Depends(require("chat"))):
    """Browser-side speech-to-text lands here as plain text; we route it to chat()."""
    from core.orchestrator import chat
    return await chat(cmd.text, profile=profile)


@router.post("/speak")
async def speak_endpoint(req: SpeakRequest, _: str = Depends(require("use_voice"))):
    """Speak text through the host's speakers using the configured engine+voice."""
    result = voice_engines.speak(req.text)
    if not result.get("ok"):
        return {"ok": False, "error": "No working voice engine on this host.",
                "current": voice_engines.get_config()}
    return result


@router.get("/engines")
async def list_voice_engines(_: str = Depends(require("use_voice"))):
    engines = voice_engines.list_engines()
    return {
        "engines": [
            {
                "id": e.id, "name": e.name, "available": e.available,
                "reason": e.reason, "supports_download": e.supports_download,
                "voices": [
                    {
                        "id": v.id, "name": v.name, "language": v.language,
                        "gender": v.gender, "engine": v.engine,
                        "installed": v.installed, "size_mb": v.size_mb,
                    }
                    for v in e.voices
                ],
            }
            for e in engines
        ],
        "current": voice_engines.get_config(),
    }


@router.get("/config")
async def get_voice_config(_: str = Depends(require("use_voice"))):
    return voice_engines.get_config()


@router.post("/config")
async def set_voice_config(req: VoiceConfig, _: str = Depends(require("configure_integrations"))):
    if req.engine and req.engine not in ("pyttsx3", "espeak-ng", "piper"):
        raise HTTPException(400, f"Unknown engine: {req.engine}")
    cfg = voice_engines.set_config(
        engine=req.engine, voice_id=req.voice_id,
        rate=req.rate, volume=req.volume,
    )
    return {"ok": True, "config": cfg}


@router.post("/preview")
async def preview(req: PreviewRequest, _: str = Depends(require("use_voice"))):
    """Render a WAV preview of the requested engine+voice and return the file.

    This does NOT change the stored config — it's just a test-drive.  The
    browser <audio> element plays the returned blob directly.
    """
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
        wav = Path(tf.name)
    ok = voice_engines.render_wav(req.text, req.engine, req.voice_id, wav)
    if not ok:
        try:
            wav.unlink()
        except OSError:
            pass
        raise HTTPException(
            400,
            f"Engine {req.engine} could not render (not installed, or voice not available).",
        )
    return FileResponse(
        path=str(wav), media_type="audio/wav",
        filename=f"preview-{req.engine}-{req.voice_id or 'default'}.wav",
    )


@router.post("/download")
async def download_voice(req: DownloadRequest, _: str = Depends(require("configure_integrations"))):
    """Download a Piper voice from the Rhasspy HuggingFace catalog.

    Only `piper` supports downloads today — pyttsx3/espeak-ng ship their
    voices with the OS package.
    """
    result = await voice_engines.download_piper_voice(req.voice_id)
    return result


@router.get("/wake-word")
async def get_wake_word():
    from core.config import settings
    return {"wake_word": settings.wake_word}


# ---------- Speech-to-text / wake-word engines ----------

from services import stt_engines


class SttConfig(BaseModel):
    engine: Optional[str] = None
    wake_word: Optional[str] = None
    model_id: Optional[str] = None


class SttDownloadRequest(BaseModel):
    engine: str
    model_id: str


@router.get("/stt/engines")
async def list_stt_engines(_: str = Depends(require("use_voice"))):
    engines = stt_engines.list_engines()
    return {
        "engines": [
            {
                "id": e.id, "name": e.name, "available": e.available,
                "reason": e.reason,
                "supports_wake_word": e.supports_wake_word,
                "supports_stt": e.supports_stt,
                "models": [
                    {"id": m.id, "name": m.name, "language": m.language,
                     "size_mb": m.size_mb, "installed": m.installed,
                     "engine": m.engine}
                    for m in e.models
                ],
            }
            for e in engines
        ],
        "current": stt_engines.get_config(),
    }


@router.get("/stt/config")
async def get_stt_config(_: str = Depends(require("use_voice"))):
    return stt_engines.get_config()


@router.post("/stt/config")
async def set_stt_config(req: SttConfig,
                         _: str = Depends(require("configure_integrations"))):
    return {"ok": True, "config": stt_engines.set_config(
        engine=req.engine, wake_word=req.wake_word, model_id=req.model_id,
    )}


@router.post("/stt/download")
async def download_stt_model(req: SttDownloadRequest,
                             _: str = Depends(require("configure_integrations"))):
    return await stt_engines.download_model(req.engine, req.model_id)


# ---------- Speaker recognition / voice training ----------

class SpeakerCreate(BaseModel):
    name: str
    profile: str = "limited"  # brixby auth profile when this voice is recognised
    family_member_id: str = ""


@router.get("/speakers")
async def list_speakers(_: str = Depends(require("configure_integrations"))):
    """List all enrolled speaker profiles."""
    from services.speaker import list_speakers as _ls, safe_view
    return {"speakers": [safe_view(s) for s in _ls()]}


@router.post("/speakers")
async def create_speaker(body: SpeakerCreate,
                         _: str = Depends(require("configure_integrations"))):
    """Create a new speaker enrollment slot (no audio yet)."""
    from services.speaker import create_speaker as _cs
    if body.profile not in ("admin", "mod", "limited"):
        raise HTTPException(400, f"Unknown profile: {body.profile}")
    spk = _cs(body.name, body.profile, body.family_member_id)
    return {"ok": True, "speaker": spk}


@router.post("/speakers/{speaker_id}/sample")
async def add_voice_sample(speaker_id: str, request: Request,
                           _: str = Depends(require("configure_integrations"))):
    """Upload a raw audio sample (WAV or WebM/Opus) for a speaker.

    Send the audio bytes as the raw request body (Content-Type: audio/*).
    Minimum 0.3 s of clear speech per sample; at least 3 samples needed to enroll.
    """
    from services.speaker import add_sample
    audio = await request.body()
    if not audio:
        raise HTTPException(400, "Audio data required in request body")
    return add_sample(speaker_id, audio)


@router.delete("/speakers/{speaker_id}")
async def delete_speaker(speaker_id: str,
                         _: str = Depends(require("configure_integrations"))):
    """Delete a speaker profile and all its voice data."""
    from services.speaker import delete_speaker as _del
    if not _del(speaker_id):
        raise HTTPException(404, "Speaker not found")
    return {"ok": True}


@router.post("/speakers/identify")
async def identify_speaker(request: Request,
                           _: str = Depends(require("use_voice"))):
    """Identify who is speaking from a raw audio clip.

    Returns {ok, speaker_id, name, profile, confidence} if a match is found
    above the similarity threshold, or {ok: false, error, confidence} if not.
    """
    from services.speaker import identify
    audio = await request.body()
    if not audio:
        raise HTTPException(400, "Audio data required in request body")
    return identify(audio)
