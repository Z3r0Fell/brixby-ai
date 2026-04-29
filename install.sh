#!/bin/bash
# BRIXBY v3.3 — one-command installer
# Distro-aware: Arch (Docker MongoDB), Debian/Ubuntu (official apt repo),
# Fedora (official yum repo).  All MongoDB paths end with the same result:
# MongoDB 7 listening on 127.0.0.1:27017, enabled at boot.
set -e

echo "╔════════════════════════════════════════════╗"
echo "║          BRIXBY v3.3 Installer             ║"
echo "╚════════════════════════════════════════════╝"
echo ""

INSTALL_DIR="$HOME/.local/share/brixby"
SOURCE_DIR="$(cd "$(dirname "$0")" && pwd)"
DATA_DIR="$INSTALL_DIR/data"

# ---------- OS detection (mutually exclusive) ----------
DISTRO=""
if   command -v pacman  >/dev/null 2>&1 && [ -f /etc/arch-release ]; then DISTRO=arch
elif command -v apt-get >/dev/null 2>&1 && [ -f /etc/debian_version ]; then DISTRO=debian
elif command -v dnf     >/dev/null 2>&1; then DISTRO=fedora
elif command -v yum     >/dev/null 2>&1; then DISTRO=rhel
else
    echo "⚠️  Unknown distro.  This installer supports Arch, Debian/Ubuntu, Fedora, RHEL."
    echo "    Proceeding with generic steps — you'll need to install MongoDB manually."
    DISTRO=generic
fi
echo "→ Detected: $DISTRO"

# ---------- File layout ----------
echo "→ Installing to $INSTALL_DIR"
mkdir -p "$INSTALL_DIR"

echo "→ Copying files..."
# Avoid recursive copy-into-self if user ran installer from INSTALL_DIR.
if [ "$(realpath "$SOURCE_DIR")" != "$(realpath "$INSTALL_DIR")" ]; then
    if command -v rsync >/dev/null 2>&1; then
        # NOTE: no --delete-excluded here — that would wipe our data dir.
        rsync -a \
            --exclude='venv' --exclude='data' --exclude='__pycache__' \
            --exclude='.git' --exclude='node_modules' --exclude='.venv' \
            "$SOURCE_DIR/" "$INSTALL_DIR/"
    else
        # Fallback — tar honors --exclude, portable.
        ( cd "$SOURCE_DIR" && tar --exclude='./venv' --exclude='./data' \
            --exclude='./__pycache__' --exclude='./.git' \
            --exclude='./node_modules' --exclude='./.venv' -cf - . ) | \
        ( cd "$INSTALL_DIR" && tar -xf - )
    fi
fi

# Create the data layout AFTER the sync so it can't be wiped by an exclude.
mkdir -p "$DATA_DIR" "$DATA_DIR/piper_voices" \
         "$DATA_DIR/stt_models" "$DATA_DIR/db_snapshots"

echo "→ Tightening data dir perms (700)..."
chmod 700 "$DATA_DIR" "$INSTALL_DIR"

# ---------- Python venv ----------
echo "→ Creating Python environment..."
cd "$INSTALL_DIR"
python3 -m venv venv
# shellcheck disable=SC1091
source venv/bin/activate
pip install --upgrade pip -q
pip install -r requirements.txt -q

# Shorthand — a pymongo-based Mongo-ping, no mongosh dependency.
ping_mongo() {
    "$INSTALL_DIR/venv/bin/python" - <<'PY'
import os, sys, time
try:
    from pymongo import MongoClient
    url = os.environ.get("MONGO_URL", "mongodb://127.0.0.1:27017")
    MongoClient(url, serverSelectionTimeoutMS=500).admin.command("ping")
    sys.exit(0)
except Exception:
    sys.exit(1)
PY
}

wait_for_mongo() {
    echo -n "  Waiting for MongoDB"
    for i in $(seq 1 60); do
        if ping_mongo; then echo " ✓ (${i}s)"; return 0; fi
        echo -n "."; sleep 1
    done
    echo ""
    echo "❌ MongoDB did not come up within 60s."
    return 1
}

# ---------- System deps + MongoDB per distro ----------
case "$DISTRO" in

arch)
    echo "→ Installing nmap, espeak-ng via pacman..."
    sudo pacman -S --needed --noconfirm nmap espeak-ng rsync

    # MongoDB: AUR is optional and friction-heavy.  Default to Docker — same
    # result (Mongo 7 on 127.0.0.1:27017, auto-start on boot), zero AUR deps.
    if ! command -v docker >/dev/null 2>&1; then
        echo "→ Installing Docker (needed for MongoDB on Arch)..."
        sudo pacman -S --needed --noconfirm docker
        sudo systemctl enable --now docker
        sudo usermod -aG docker "$USER"
        echo "  ⚠️  Log out and back in for docker group membership to apply."
    else
        sudo systemctl enable --now docker 2>/dev/null || true
    fi

    if ! sudo docker ps -a --format '{{.Names}}' | grep -q '^brixby-mongo$'; then
        echo "→ Creating brixby-mongo Docker container (Mongo 7, bind 127.0.0.1)..."
        sudo docker run -d --name brixby-mongo --restart unless-stopped \
            -p 127.0.0.1:27017:27017 \
            -v brixby-mongo-data:/data/db \
            mongo:7
    else
        echo "→ brixby-mongo container exists — starting if stopped..."
        sudo docker start brixby-mongo >/dev/null 2>&1 || true
    fi
    wait_for_mongo || exit 1
    ;;

debian)
    echo "→ Installing nmap, espeak-ng, curl, gnupg..."
    sudo apt-get update -qq
    sudo apt-get install -y nmap espeak-ng curl gnupg lsb-release rsync

    if ! command -v mongod >/dev/null 2>&1; then
        echo "→ Adding MongoDB 7.0 apt repo..."
        curl -fsSL https://pgp.mongodb.com/server-7.0.asc | \
            sudo gpg -o /usr/share/keyrings/mongodb-server-7.0.gpg --dearmor
        CODENAME="$(lsb_release -cs)"
        echo "deb [ arch=amd64,arm64 signed-by=/usr/share/keyrings/mongodb-server-7.0.gpg ] https://repo.mongodb.org/apt/ubuntu ${CODENAME}/mongodb-org/7.0 multiverse" | \
            sudo tee /etc/apt/sources.list.d/mongodb-org-7.0.list >/dev/null
        sudo apt-get update -qq
        sudo apt-get install -y mongodb-org mongodb-mongosh
    fi

    if [ -f /etc/mongod.conf ]; then
        sudo sed -i -E 's/^(\s*bindIp:).*/\1 127.0.0.1/' /etc/mongod.conf
    fi
    sudo systemctl enable --now mongod
    wait_for_mongo || exit 1
    ;;

fedora|rhel)
    PKG=$(command -v dnf || command -v yum)
    echo "→ Installing nmap, espeak-ng..."
    sudo "$PKG" install -y nmap espeak-ng curl rsync

    if ! command -v mongod >/dev/null 2>&1; then
        echo "→ Adding MongoDB 7.0 yum repo..."
        sudo tee /etc/yum.repos.d/mongodb-org-7.0.repo >/dev/null <<'EOF'
[mongodb-org-7.0]
name=MongoDB Repository
baseurl=https://repo.mongodb.org/yum/redhat/$releasever/mongodb-org/7.0/x86_64/
gpgcheck=1
enabled=1
gpgkey=https://pgp.mongodb.com/server-7.0.asc
EOF
        sudo "$PKG" install -y mongodb-org mongodb-mongosh
    fi

    if [ -f /etc/mongod.conf ]; then
        sudo sed -i -E 's/^(\s*bindIp:).*/\1 127.0.0.1/' /etc/mongod.conf
    fi
    sudo systemctl enable --now mongod
    wait_for_mongo || exit 1
    ;;

generic)
    echo "⚠️  Skipping system package install.  You'll need to install manually:"
    echo "    - nmap"
    echo "    - espeak-ng"
    echo "    - MongoDB 7 listening on 127.0.0.1:27017"
    echo ""
    read -r -p "Continue anyway? (y/N) " ans
    [[ "$ans" =~ ^[Yy]$ ]] || exit 1
    wait_for_mongo || echo "  (continuing without Mongo — BRIXBY will refuse to start)"
    ;;
esac

# ---------- Seed brixby db + indexes ----------
echo "→ Seeding brixby db + indexes..."
"$INSTALL_DIR/venv/bin/python" - <<'PY'
import os
from pymongo import MongoClient
url = os.environ.get("MONGO_URL", "mongodb://127.0.0.1:27017")
client = MongoClient(url, serverSelectionTimeoutMS=5000)
db = client["brixby"]
if db.state.count_documents({"_id": "singleton"}) == 0:
    from datetime import datetime, timezone
    db.state.insert_one({"_id": "singleton", "version": "bootstrap",
                         "created_at": datetime.now(timezone.utc).isoformat()})
db.state.create_index("_id", name="brixby_state__id")
db.events.create_index([("t", -1)], name="brixby_events_t")
db.tasks.create_index("id", unique=True, name="brixby_tasks_id")
db.tasks.create_index("status", name="brixby_tasks_status")
db.tasks.create_index([("requested_at", -1)], name="brixby_tasks_requested_at")
print("  ✓ db seeded + indexes created")
PY

# ---------- iptables sudoers ----------
echo ""
echo "→ Device blocking uses iptables and needs passwordless sudo."
if [ -f /etc/sudoers.d/brixby ]; then
    echo "  already installed — skipping."
else
    read -r -p "  Add sudoers entry for iptables + package manager (y/N)? " ans
    if [[ "$ans" =~ ^[Yy]$ ]]; then
        IPTABLES_PATH="$(command -v iptables || echo /usr/sbin/iptables)"
        {
            echo "$USER ALL=(root) NOPASSWD: $IPTABLES_PATH"
            case "$DISTRO" in
                arch)   echo "$USER ALL=(root) NOPASSWD: $(command -v pacman)"   ;;
                debian) echo "$USER ALL=(root) NOPASSWD: $(command -v apt-get)"  ;;
                fedora|rhel) echo "$USER ALL=(root) NOPASSWD: $(command -v dnf || command -v yum)" ;;
            esac
        } | sudo tee /etc/sudoers.d/brixby >/dev/null
        sudo chmod 440 /etc/sudoers.d/brixby
        echo "  ✓ /etc/sudoers.d/brixby installed."
    fi
fi

# ---------- .env template ----------
if [ ! -f "$INSTALL_DIR/.env" ]; then
    cat > "$INSTALL_DIR/.env" <<EOF
# BRIXBY v3.3 environment
MONGO_URL=mongodb://127.0.0.1:27017
DB_NAME=brixby
BRIXBY_DATA=$DATA_DIR
OLLAMA_HOST=http://localhost:11434
OLLAMA_MODEL=llama3.2:3b
# Preflight knobs
BRIXBY_DB_WAIT_SECONDS=30
# BRIXBY_SKIP_DB_PREFLIGHT=1  # ONLY set this if you genuinely want JSON fallback
# First-run admin/mod seeding — leave blank to set via the dashboard.
# BRIXBY_DEFAULT_ADMIN_TOKEN=
# BRIXBY_DEFAULT_MOD_TOKEN=
EOF
    chmod 600 "$INSTALL_DIR/.env"
    echo "  ✓ $INSTALL_DIR/.env created (chmod 600)"
fi

# ---------- systemd unit ----------
echo ""
echo "→ Installing systemd user-instance unit for BRIXBY…"
chmod +x "$INSTALL_DIR/scripts/wait_for_mongo.py" 2>/dev/null || true

if [ -f "$INSTALL_DIR/systemd/brixby@.service" ]; then
    UNIT_TMP="$(mktemp)"
    cp "$INSTALL_DIR/systemd/brixby@.service" "$UNIT_TMP"

    # Arch uses Docker MongoDB (no mongod.service) — swap the dependency.
    if [ "$DISTRO" = "arch" ]; then
        sed -i -E 's|^Requires=mongod\.service|Requires=docker.service|' "$UNIT_TMP"
    fi

    sudo cp "$UNIT_TMP" /etc/systemd/system/brixby@.service
    rm "$UNIT_TMP"
    sudo systemctl daemon-reload
    sudo systemctl enable "brixby@$USER.service" 2>/dev/null || true
    echo "  ✓ sudo systemctl start brixby@$USER.service   (to start)"
    echo "  ✓ sudo systemctl status brixby@$USER.service  (to check)"
    echo "  ✓ journalctl -u brixby@$USER.service -f       (to tail logs)"
fi

# ---------- Home Assistant (optional; skip if already present) ----------
echo ""
HA_DIR="$HOME/homeassistant"
if [ -f "$HA_DIR/docker-compose.yml" ]; then
    echo "→ Home Assistant already installed at $HA_DIR — skipping."
elif command -v docker >/dev/null 2>&1; then
    read -r -p "→ Install Home Assistant in Docker at $HA_DIR ? (y/N) " ans
    if [[ "$ans" =~ ^[Yy]$ ]]; then
        mkdir -p "$HA_DIR/config"
        cat > "$HA_DIR/docker-compose.yml" <<'EOF'
services:
  homeassistant:
    container_name: homeassistant
    image: ghcr.io/home-assistant/home-assistant:stable
    volumes:
      - ./config:/config
      - /etc/localtime:/etc/localtime:ro
      - /run/dbus:/run/dbus:ro
    ports:
      - "8123:8123"
    restart: unless-stopped
    privileged: true
EOF
        (cd "$HA_DIR" && (sudo docker compose up -d 2>/dev/null || \
            sudo docker-compose up -d 2>/dev/null)) || true
    fi
fi

# ---------- Summary ----------
echo ""
echo "✅ Installation complete!"
echo ""
echo "MongoDB status:"
if [ "$DISTRO" = "arch" ]; then
    echo "  sudo docker ps | grep brixby-mongo"
else
    echo "  sudo systemctl status mongod"
fi
echo ""
echo "BRIXBY:"
echo "  sudo systemctl start brixby@$USER.service"
echo "  open http://localhost:8000 — set your admin + mod tokens"
echo ""
echo "Next: ollama serve &  &&  ollama pull llama3.2:3b"
echo ""
