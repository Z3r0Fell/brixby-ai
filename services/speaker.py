"""Speaker recognition — enroll family voices, identify speakers from audio.

Algorithm: per-speaker mean MFCC vector (13 coefficients) computed from all
enrolled samples.  Identification uses cosine similarity against the stored
mean; threshold is configurable (default 0.82).

Requirements: numpy (in requirements.txt).  No external ML libraries needed.
Audio conversion: uses ffmpeg if available (handles webm/opus from browser
MediaRecorder), otherwise falls back to parsing raw WAV directly.

Storage: speaker profiles live in state["speakers"] in the BRIXBY store.
The raw MFCC sample vectors are kept so re-enrollment can rebuild the mean.
"""
from __future__ import annotations

import io
import os
import subprocess
import tempfile
import uuid
import wave
from typing import Dict, List, Optional, Tuple

import numpy as np

from core.memory import load, mutate

_DEFAULT_THRESHOLD = 0.82
_MIN_SAMPLES = 3  # Minimum samples before a speaker is considered enrolled.
_N_MFCC = 13


# ---------- Audio helpers ----------

def _to_pcm_float(audio_bytes: bytes) -> Optional[np.ndarray]:
    """Convert arbitrary audio (webm, opus, wav, …) to 16 kHz mono float32.

    Tries ffmpeg first; falls back to parsing raw WAV if ffmpeg not available.
    Returns None on failure.
    """
    in_fd, in_path = tempfile.mkstemp(suffix=".audio")
    out_path = in_path + ".wav"
    try:
        with os.fdopen(in_fd, "wb") as f:
            f.write(audio_bytes)
        try:
            r = subprocess.run(
                ["ffmpeg", "-y", "-i", in_path,
                 "-ar", "16000", "-ac", "1", "-f", "wav", out_path],
                capture_output=True, timeout=15,
            )
            if r.returncode == 0:
                return _read_wav(out_path)
        except FileNotFoundError:
            pass  # ffmpeg not installed — try raw WAV fallback
        return _parse_wav_bytes(audio_bytes)
    except Exception:
        return None
    finally:
        try: os.unlink(in_path)
        except OSError: pass
        try: os.unlink(out_path)
        except OSError: pass


def _read_wav(path: str) -> Optional[np.ndarray]:
    try:
        with wave.open(path) as wf:
            raw = wf.readframes(wf.getnframes())
        return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    except Exception:
        return None


def _parse_wav_bytes(data: bytes) -> Optional[np.ndarray]:
    try:
        with wave.open(io.BytesIO(data)) as wf:
            raw = wf.readframes(wf.getnframes())
        return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    except Exception:
        return None


# ---------- MFCC (numpy-only) ----------

def _mfcc(signal: np.ndarray, sr: int = 16000) -> Optional[np.ndarray]:
    """Compute MFCC matrix [n_frames × _N_MFCC] using numpy only."""
    if signal is None or len(signal) < sr * 0.3:
        return None

    n_mfcc = _N_MFCC
    frame_len = int(sr * 0.025)   # 25 ms frames
    hop_len   = int(sr * 0.010)   # 10 ms hop
    n_fft = 512
    n_mels = 40

    # Pre-emphasis.
    signal = np.append(signal[0], signal[1:] - 0.97 * signal[:-1])

    # Frame + window.
    n_frames = max(1, 1 + (len(signal) - frame_len) // hop_len)
    idx = np.arange(frame_len)[None, :] + hop_len * np.arange(n_frames)[:, None]
    idx = np.clip(idx, 0, len(signal) - 1)
    frames = signal[idx] * np.hamming(frame_len)

    # Power spectrum.
    mag_sq = np.abs(np.fft.rfft(frames, n=n_fft)) ** 2

    # Mel filterbank.
    low_hz, high_hz = 80.0, sr / 2
    low_mel  = 2595 * np.log10(1 + low_hz  / 700)
    high_mel = 2595 * np.log10(1 + high_hz / 700)
    mel_pts  = np.linspace(low_mel, high_mel, n_mels + 2)
    hz_pts   = 700 * (10 ** (mel_pts / 2595) - 1)
    bins     = np.floor((n_fft + 1) * hz_pts / sr).astype(int).clip(0, n_fft // 2)

    fbank = np.zeros((n_mels, n_fft // 2 + 1))
    for m in range(1, n_mels + 1):
        lo, mid, hi = bins[m - 1], bins[m], bins[m + 1]
        if mid > lo:
            fbank[m - 1, lo:mid] = (np.arange(lo, mid) - lo) / (mid - lo)
        if hi > mid:
            fbank[m - 1, mid:hi] = (hi - np.arange(mid, hi)) / (hi - mid)

    fb = np.dot(mag_sq, fbank.T)
    fb = np.where(fb == 0, np.finfo(float).eps, fb)
    log_fb = np.log(fb)

    # DCT.
    n_range = np.arange(n_mfcc)
    k_range = np.arange(n_mels)
    dct_m   = np.cos(np.pi * np.outer(n_range, 2 * k_range + 1) / (2 * n_mels))
    return np.dot(dct_m, log_fb.T).T  # [n_frames × n_mfcc]


def extract_features(audio_bytes: bytes) -> Optional[np.ndarray]:
    """Return mean MFCC vector (shape: (_N_MFCC,)) or None on failure."""
    pcm = _to_pcm_float(audio_bytes)
    if pcm is None:
        return None
    m = _mfcc(pcm)
    if m is None or len(m) == 0:
        return None
    return m.mean(axis=0)


# ---------- Similarity ----------

def _cosine(a: np.ndarray, b: np.ndarray) -> float:
    na, nb = np.linalg.norm(a), np.linalg.norm(b)
    if na < 1e-9 or nb < 1e-9:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


# ---------- Store helpers ----------

def list_speakers() -> List[Dict]:
    return list((load().get("speakers") or {}).values())


def get_speaker(speaker_id: str) -> Optional[Dict]:
    return (load().get("speakers") or {}).get(speaker_id)


def _save_speaker(spk: Dict):
    def _up(s):
        s.setdefault("speakers", {})[spk["id"]] = spk
    mutate(_up)


def delete_speaker(speaker_id: str) -> bool:
    found = False
    def _del(s):
        nonlocal found
        spkrs = s.get("speakers") or {}
        if speaker_id in spkrs:
            del spkrs[speaker_id]
            s["speakers"] = spkrs
            found = True
    mutate(_del)
    return found


def safe_view(spk: Dict) -> Dict:
    """Return speaker dict safe to send to client (strip raw sample vectors)."""
    return {k: v for k, v in spk.items() if k not in ("mfcc_mean", "mfcc_samples")}


# ---------- Public API ----------

def create_speaker(name: str, profile: str = "limited",
                   family_member_id: str = "") -> Dict:
    """Create a new speaker enrollment record (no samples yet)."""
    import time
    spk = {
        "id": f"spk_{uuid.uuid4().hex[:12]}",
        "name": name,
        "profile": profile,
        "family_member_id": family_member_id,
        "sample_count": 0,
        "enrolled": False,
        "created_at": time.time(),
        "mfcc_mean": None,
        "mfcc_samples": [],
    }
    _save_speaker(spk)
    return safe_view(spk)


def add_sample(speaker_id: str, audio_bytes: bytes) -> Dict:
    """Add a voice sample to a speaker.  Returns status dict."""
    spk = get_speaker(speaker_id)
    if not spk:
        return {"ok": False, "error": "Speaker not found"}

    feats = extract_features(audio_bytes)
    if feats is None:
        return {
            "ok": False,
            "error": "Could not extract features — need at least 0.3 s of clear speech "
                     "as WAV/WebM audio. Make sure ffmpeg is installed for browser recordings.",
        }

    samples: List[List[float]] = spk.get("mfcc_samples") or []
    samples.append(feats.tolist())
    spk["mfcc_samples"] = samples
    spk["sample_count"] = len(samples)

    if len(samples) >= _MIN_SAMPLES:
        arr = np.array(samples)
        spk["mfcc_mean"] = arr.mean(axis=0).tolist()
        spk["enrolled"] = True

    _save_speaker(spk)
    return {
        "ok": True,
        "sample_count": spk["sample_count"],
        "enrolled": spk["enrolled"],
        "samples_needed": max(0, _MIN_SAMPLES - spk["sample_count"]),
    }


def identify(audio_bytes: bytes, threshold: float = _DEFAULT_THRESHOLD) -> Dict:
    """Identify a speaker from audio.  Returns best match or no-match dict."""
    feats = extract_features(audio_bytes)
    if feats is None:
        return {"ok": False, "error": "Could not extract features from audio"}

    candidates = [s for s in list_speakers()
                  if s.get("enrolled") and s.get("mfcc_mean")]
    if not candidates:
        return {"ok": False, "error": "No enrolled speakers to compare against"}

    best: Optional[Dict] = None
    best_score = -1.0
    for spk in candidates:
        score = _cosine(feats, np.array(spk["mfcc_mean"]))
        if score > best_score:
            best_score, best = score, spk

    if best and best_score >= threshold:
        return {
            "ok": True,
            "speaker_id": best["id"],
            "name": best["name"],
            "profile": best["profile"],
            "confidence": round(best_score, 4),
        }
    return {
        "ok": False,
        "error": "No speaker matched above threshold",
        "confidence": round(best_score, 4) if best_score >= 0 else None,
        "threshold": threshold,
    }
