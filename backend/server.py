"""Supervisor entry point for the Emergent cloud preview.

Supervisor runs `uvicorn server:app --host 0.0.0.0 --port 8001` from
/app/backend.  The real BRIXBY app lives one directory up at /app/api/main.py
(so the existing ./start.sh + repo layout stays intact for local deploys).
This wrapper just adjusts sys.path and re-exports the FastAPI app.
"""
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

# /app is the project root — add it to sys.path so `import api.main` resolves.
_APP_ROOT = Path(__file__).resolve().parent.parent
if str(_APP_ROOT) not in sys.path:
    sys.path.insert(0, str(_APP_ROOT))

# Make the venv's bin/ visible to shutil.which() so piper/espeak-ng/etc.
# installed via pip are discoverable when supervisor spawns us without
# activating the venv.
_venv_bin = Path(sys.executable).parent
_path = os.environ.get("PATH", "")
if str(_venv_bin) not in _path:
    os.environ["PATH"] = f"{_venv_bin}:{_path}"

# Load .env BEFORE importing api.main so BRIXBY_DEFAULT_ADMIN_TOKEN and
# other env-only knobs are visible to os.environ lookups at startup.
load_dotenv(Path(__file__).resolve().parent / ".env")

# Persistent data dir inside /app so restarts don't wipe the admin token /
# discovered devices / chat history.
os.environ.setdefault("BRIXBY_DATA", str(_APP_ROOT / ".brixby_data"))

# Hard preflight: block until MongoDB answers or bail loudly.  BRIXBY is
# useless without its store; we'd rather fail the boot cleanly than fall
# back to JSON silently and confuse the user later.
# Disable via BRIXBY_SKIP_DB_PREFLIGHT=1 if you genuinely need JSON fallback.
if os.environ.get("BRIXBY_SKIP_DB_PREFLIGHT") != "1":
    try:
        from core.db_health import wait_for_mongo, ensure_indexes
        info = wait_for_mongo(timeout_seconds=float(
            os.environ.get("BRIXBY_DB_WAIT_SECONDS", "30")
        ))
        print(f"✅ MongoDB ready in {info['waited_seconds']}s (v{info['mongo_version']})")
        idx = ensure_indexes()
        print(f"✅ Indexes verified: {sum(len(v) for v in idx.values())} total")
    except Exception as e:
        print(f"❌ DB preflight failed: {e}")
        # Re-raise so supervisor marks us as crashed — systemd unit uses
        # Restart=on-failure so it'll retry once Mongo comes up.
        raise

from api.main import app  # noqa: E402

__all__ = ["app"]
