#!/usr/bin/env python3
"""Wait-for-MongoDB preflight used by the BRIXBY systemd unit.

Runs from the venv; only dependency is pymongo (already installed by the
installer).  Exit 0 when Mongo is reachable, exit 1 after 60s of trying.

Intentionally kept self-contained — no imports from the BRIXBY package —
so it works even if /app code is half-loaded during upgrades.
"""
import os
import sys
import time


def main() -> int:
    url = os.environ.get("MONGO_URL", "mongodb://127.0.0.1:27017")
    deadline = float(os.environ.get("BRIXBY_DB_WAIT_SECONDS", "60"))
    try:
        from pymongo import MongoClient
    except ImportError:
        print("❌ pymongo not available — venv broken?", file=sys.stderr)
        return 1

    start = time.monotonic()
    last_err = ""
    i = 0
    while time.monotonic() - start < deadline:
        i += 1
        try:
            MongoClient(url, serverSelectionTimeoutMS=500).admin.command("ping")
            print(f"MongoDB ready ({int(time.monotonic() - start)}s)")
            return 0
        except Exception as e:
            last_err = str(e)
            time.sleep(1)
    print(f"❌ MongoDB not ready after {deadline:.0f}s — last error: {last_err}",
          file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
