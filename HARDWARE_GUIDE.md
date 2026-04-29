# BRIXBY v3 — Hardware Setup Guide

## Your Hardware Stack

- **ASUS Laptop (Arch Linux)** — main server, meant to run 24/7 with the power brick
- **Echo Show 5** — voice interface and visual display
- **Alexa Smart Plugs** — controllable outlets
- **Alexa Doorbell Camera** — security feed

---

## Getting Started

### 1. Install BRIXBY on the ASUS Laptop

```bash
cd ~/Downloads
unzip brixby_v3_complete.zip
cd brixby_v3
./install.sh
```

The installer detects Arch Linux and pulls `nmap` via pacman automatically.

Then:
```bash
ollama pull llama3.2:3b
cd ~/.local/share/brixby
./start.sh
```

### 2. Access BRIXBY from the Echo Show 5

The quickest way to get a usable interface on the Echo Show 5:

1. Open **Silk Browser** on the Echo Show 5
2. Navigate to `http://YOUR-LAPTOP-IP:8000` — find the IP on the laptop with `ip addr`
3. Pin the page to Home or add it to favorites

From there you have the full BRIXBY dashboard on the Echo Show screen and can run any of these commands directly:
- "Who just joined my network?"
- "Block that unknown device"
- "Is everything secure?"

### 3. Smart Plugs and Doorbell Camera

For now, native Alexa voice is the fastest path to those devices:
- "Alexa, turn off living room plug"
- "Alexa, show front door camera"
- "Alexa, is the doorbell ringing?"

BRIXBY's role at this stage is the AI layer on top — complex questions, network-wide visibility, and automatic blocking of unknown devices. Voice integration with the Echo ("Alexa, ask BRIXBY to turn off the plug") requires a custom skill or a Home Assistant bridge and can be added when you're ready. See `ALEXA_SKILL.md` and `AMAZON_INTEGRATION.md` for those paths.

### 4. Running 24/7

- Plug in the power brick
- Close the laptop lid — Arch handles lid-close correctly by default
- BRIXBY runs in the background as long as the machine is on
- For auto-start on boot, a systemd service file is included — see `systemd/brixby@.service`

---

## Next Steps

When you want to go deeper:

1. **Custom Alexa Skill** — say directly to the Echo Show: "Alexa, ask BRIXBY who is on the network" or "Alexa, tell BRIXBY to block the camera." See `ALEXA_SKILL.md`.

2. **Real device control** — smart plugs and doorbell via the Alexa API or a Home Assistant bridge. See `AMAZON_INTEGRATION.md`.

3. **Doorbell notifications** — push alerts to the BRIXBY dashboard and optionally to Telegram.

---

The Arch Linux laptop paired with Echo Show 5 and the Alexa ecosystem is a solid foundation for a local-first smart home setup. Everything is in place — run the install, open the dashboard on the Echo Show, and go from there.
