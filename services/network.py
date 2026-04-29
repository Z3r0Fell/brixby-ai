"""Network scanning + real iptables-based blocking for BRIXBY.

Blocking is enforced via iptables INPUT + OUTPUT DROP rules on this host.
That means a blocked IP cannot reach this machine, and this machine cannot
reach it.  It does NOT stop the blocked device from talking to other LAN
devices or the internet — that requires router-level control (Eero API,
coming later).  For a home-brain laptop this is genuinely useful as
quarantine, and it's real, not a stub.

We try iptables directly first (in case it's run with CAP_NET_ADMIN), then
fall back to `sudo -n iptables`.  If neither works the block is recorded in
memory only and a warning is logged — the UI will still reflect the state
and the block becomes real the moment iptables is usable.
"""
import asyncio
import re
import socket
import subprocess
from typing import Dict, List, Tuple

from core.memory import load, save, add_event, mutate, get_devices

# Chains where we drop traffic + the iptables flag that targets the IP.
# INPUT  -s <ip>  => drop packets FROM the device (they can't reach us)
# OUTPUT -d <ip>  => drop packets TO the device (we can't reach them)
_BLOCK_CHAINS: List[Tuple[str, str]] = [
    ("INPUT", "-s"),
    ("OUTPUT", "-d"),
]

_IP_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")


def _is_ip(s: str) -> bool:
    if not s or not _IP_RE.match(s):
        return False
    return all(0 <= int(p) <= 255 for p in s.split("."))


def get_local_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "192.168.1.1"


def _scan_arp() -> List[Dict]:
    """Parse `ip neigh show` into device dicts.

    Format:  "192.168.1.1 dev eth0 lladdr aa:bb:cc:dd:ee:ff REACHABLE"
    Previous version indexed parts[4] blindly, which was off-by-one when the
    `lladdr` keyword wasn't at the expected position (e.g. FAILED entries).
    This version locates `lladdr` by name.
    """
    devices = []
    try:
        result = subprocess.run(
            ["ip", "neigh", "show"],
            capture_output=True, text=True, timeout=10,
        )
    except Exception as e:
        print(f"ARP scan error: {e}")
        return devices

    for line in result.stdout.splitlines():
        if not any(state in line for state in ("REACHABLE", "STALE", "DELAY", "PROBE")):
            continue
        parts = line.split()
        if len(parts) < 4:
            continue
        ip = parts[0]
        mac = "unknown"
        if "lladdr" in parts:
            idx = parts.index("lladdr")
            if idx + 1 < len(parts):
                mac = parts[idx + 1]
        devices.append({
            "ip": ip,
            "mac": mac,
            "name": f"device-{ip.split('.')[-1]}",
            "online": True,
            "method": "arp",
        })
    return devices


def _scan_nmap(network: str) -> List[Dict]:
    devices = []
    try:
        result = subprocess.run(
            ["nmap", "-sn", network, "--max-retries", "1"],
            capture_output=True, text=True, timeout=30,
        )
    except FileNotFoundError:
        print("nmap not installed — skipping nmap sweep (install with your package manager)")
        return devices
    except Exception as e:
        print(f"nmap error: {e}")
        return devices

    current_name = None
    for line in result.stdout.splitlines():
        if "Nmap scan report for" in line:
            # "Nmap scan report for hostname (192.168.1.1)" OR
            # "Nmap scan report for 192.168.1.1"
            m = re.search(r"for (.+?)(?:\s*\(([\d.]+)\))?$", line.strip())
            if not m:
                continue
            host_or_ip = m.group(1).strip()
            ip_in_parens = m.group(2)
            if ip_in_parens:
                ip = ip_in_parens
                current_name = host_or_ip
            elif _is_ip(host_or_ip):
                ip = host_or_ip
                current_name = f"device-{ip.split('.')[-1]}"
            else:
                continue
            devices.append({
                "ip": ip,
                "mac": "unknown",
                "name": current_name,
                "online": True,
                "method": "nmap",
            })
    return devices


def scan_network() -> List[Dict]:
    """Hybrid ARP + nmap scan.  Synchronous — wrap in asyncio.to_thread when
    calling from async code."""
    local_ip = get_local_ip()
    network = ".".join(local_ip.split(".")[:3]) + ".0/24"
    print(f"Scanning {network} ...")

    devices = _scan_arp() + _scan_nmap(network)

    # Dedup by IP, keeping the richer entry (nmap name beats ARP's "device-N").
    merged: Dict[str, Dict] = {}
    for d in devices:
        ip = d["ip"]
        if ip not in merged:
            merged[ip] = d
        else:
            existing = merged[ip]
            # Prefer richer MAC/name from either source.
            if d.get("mac") and d["mac"] != "unknown":
                existing["mac"] = d["mac"]
            if d.get("name") and not d["name"].startswith("device-"):
                existing["name"] = d["name"]
    unique = list(merged.values())

    # Detect brand-new devices so the autonomy loop has a signal to react to.
    previous_ips = {d.get("ip") for d in get_devices()}
    mem_snap = load()
    whitelist = set(mem_snap.get("known_device_whitelist") or [])
    for d in unique:
        if d["ip"] not in previous_ips:
            add_event("new_device_seen", {"ip": d["ip"], "mac": d.get("mac"),
                                          "name": d.get("name")})
            # Check if it's a known/whitelisted device.
            mac = (d.get("mac") or "").lower()
            is_known = (d["ip"] in whitelist or mac in whitelist)
            # Also check if it belongs to a family member.
            try:
                from core.family import member_for_device
                if member_for_device(d["ip"]) or (mac and member_for_device(mac)):
                    is_known = True
            except Exception:
                pass
            if not is_known:
                try:
                    from core.guardian import handle_unknown_device
                    import asyncio as _a
                    from services.ha import _sync_loop
                    if _sync_loop and not _sync_loop.is_closed():
                        _a.run_coroutine_threadsafe(handle_unknown_device(d), _sync_loop)
                except Exception as _e:
                    print(f"guardian unknown device error: {_e}")

    # Persist the new snapshot.
    def _replace(s):
        s["devices"] = unique
    mutate(_replace)
    add_event("network_scan", {"count": len(unique)})
    return unique


# ---------- iptables-based blocking ----------

async def _run(cmd: List[str], timeout: float = 5.0) -> subprocess.CompletedProcess:
    return await asyncio.to_thread(
        subprocess.run, cmd, capture_output=True, text=True, timeout=timeout
    )


async def _iptables(args: List[str]) -> Tuple[bool, str]:
    """Run iptables with given args.  Try direct first, then sudo -n.

    Returns (success, stderr).  Success means rc==0.
    """
    cmd = ["iptables"] + args
    try:
        r = await _run(cmd)
        if r.returncode == 0:
            return True, ""
        # Direct failed — try sudo -n (non-interactive; requires NOPASSWD).
        r2 = await _run(["sudo", "-n"] + cmd)
        if r2.returncode == 0:
            return True, ""
        return False, (r2.stderr or r.stderr or "iptables failed").strip()
    except Exception as e:
        return False, str(e)


async def _rule_exists(chain: str, flag: str, ip: str) -> bool:
    ok, _ = await _iptables(["-C", chain, flag, ip, "-j", "DROP"])
    return ok


async def _ensure_blocked(ip: str) -> Tuple[bool, List[str]]:
    """Make sure iptables has DROP rules for this IP on INPUT + OUTPUT.

    Returns (any_rule_applied, error_messages).
    """
    errs = []
    any_ok = False
    for chain, flag in _BLOCK_CHAINS:
        if await _rule_exists(chain, flag, ip):
            any_ok = True
            continue
        ok, err = await _iptables(["-I", chain, flag, ip, "-j", "DROP"])
        if ok:
            any_ok = True
        else:
            errs.append(f"{chain}: {err}")
    return any_ok, errs


async def _ensure_unblocked(ip: str) -> Tuple[bool, List[str]]:
    """Remove all matching DROP rules for this IP.  Loops delete to clear dupes."""
    errs = []
    any_ok = False
    for chain, flag in _BLOCK_CHAINS:
        removed = False
        for _ in range(10):  # Safety bound in case of rule explosion.
            if not await _rule_exists(chain, flag, ip):
                break
            ok, err = await _iptables(["-D", chain, flag, ip, "-j", "DROP"])
            if ok:
                removed = True
                any_ok = True
            else:
                errs.append(f"{chain}: {err}")
                break
        if not removed and errs:
            pass  # Already recorded error.
    return any_ok, errs


async def _apply_ha_map(device_id: str, action: str) -> Dict:
    """If this device has a HA mapping, call the configured HA service.

    `action` is "block" or "allow"; we read `block_action` / `allow_action`
    from the map (format: "domain.service", e.g. "switch.turn_off").
    Returns {applied: bool, entity_id, service, error?}.
    """
    from core.memory import load
    from services.ha import get_ha

    mem = load()
    mapping = (mem.get("ha_device_map") or {}).get(device_id)
    if not mapping:
        return {"applied": False, "reason": "no mapping"}
    svc = mapping.get("block_action" if action == "block" else "allow_action")
    entity_id = mapping.get("entity_id")
    if not svc or not entity_id:
        return {"applied": False, "reason": "incomplete mapping"}
    try:
        domain, service = svc.split(".", 1)
    except ValueError:
        return {"applied": False, "reason": f"bad service format: {svc}"}
    ha = get_ha()
    ok = await ha.call_service(domain, service, entity_id=entity_id)
    return {"applied": ok, "entity_id": entity_id, "service": svc,
            "error": None if ok else "HA service call failed"}


async def block_device(device_id: str) -> bool:
    """Block via HA mapping (if any) + iptables (if available) + memory.

    Belt-and-suspenders: we try to block at every layer we can — HA gives us
    router-level pause (Eero/UniFi/etc.), iptables gives us host-level
    isolation, memory is the record of intent that the UI reflects.
    """
    def _add(s):
        blocked = s.setdefault("blocked_devices", [])
        if device_id not in blocked:
            blocked.append(device_id)
    mutate(_add)

    # 1. HA mapping (router-level — Eero via HA switch, etc.)
    ha_result = await _apply_ha_map(device_id, "block")

    # 2. iptables (host-level isolation).
    iptables_applied = False
    if _is_ip(device_id):
        iptables_applied, errs = await _ensure_blocked(device_id)
        if not iptables_applied and not ha_result.get("applied"):
            print(f"[BLOCK] iptables unavailable for {device_id}: {errs}")
    else:
        for d in get_devices():
            if d.get("name") == device_id or d.get("mac") == device_id:
                ip = d.get("ip")
                if ip and _is_ip(ip):
                    iptables_applied, _ = await _ensure_blocked(ip)
                    break

    add_event("block_device", {
        "device": device_id,
        "iptables": iptables_applied,
        "ha": ha_result,
    })
    print(f"[BLOCK] {device_id} (iptables={'on' if iptables_applied else 'off'}, "
          f"ha={'on' if ha_result.get('applied') else 'off'})")
    return True


async def allow_device(device_id: str) -> bool:
    def _remove(s):
        blocked = s.get("blocked_devices", [])
        if device_id in blocked:
            blocked.remove(device_id)
    mutate(_remove)

    ha_result = await _apply_ha_map(device_id, "allow")

    if _is_ip(device_id):
        await _ensure_unblocked(device_id)
    else:
        for d in get_devices():
            if d.get("name") == device_id or d.get("mac") == device_id:
                ip = d.get("ip")
                if ip and _is_ip(ip):
                    await _ensure_unblocked(ip)
                    break

    add_event("allow_device", {"device": device_id, "ha": ha_result})
    print(f"[ALLOW] {device_id}")
    return True


async def iptables_status() -> Dict:
    """Quick health check — can we run iptables at all?"""
    ok, err = await _iptables(["-L", "INPUT", "-n"])
    return {"iptables_available": ok, "error": err or None}
