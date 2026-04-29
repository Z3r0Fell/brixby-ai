"""Legacy TTS entrypoint — now a thin delegation layer on top of
`services/voice_engines.py`.  Kept for backward-compat with code that did
`from services.tts import speak_async, status, is_available`.
"""
from services.voice_engines import (  # noqa: F401
    speak,
    speak_async,
    status,
)


def is_available() -> bool:
    return bool(status().get("available"))
