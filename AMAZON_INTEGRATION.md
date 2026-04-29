# Amazon + Alexa + Eero Integration Guide

This covers wiring up BRIXBY with Home Assistant to get full Amazon ecosystem integration — Eero, Alexa smart home, and Echo devices all talking to each other.

## Recommended Architecture

```
Echo Show 5 / Any Echo
        ↓ (voice)
Home Assistant (Amazon integrations)
        ↓ (API)
BRIXBY (AI Brain + Profiles + Learning + TTS)
```

Home Assistant handles the Amazon-side connections. BRIXBY sits on top as the intelligent layer. This is the cleaner split — HA is already built to bridge Amazon services, and BRIXBY doesn't need to reinvent that.

---

## Setup Steps

### 1. Install the Eero Integration in Home Assistant

1. Open Home Assistant at **http://localhost:8123**
2. Go to **Settings → Devices & Services → Add Integration**
3. Search for **Eero** and select the official integration (by @ctalkington)
4. Log in with your Amazon/Eero account
5. Select your Eero 6 Mesh network

After setup you'll have visibility into all connected devices, network status, and the ability to block/unblock devices directly from HA — which means BRIXBY can do it too.

### 2. Enable the Alexa Smart Home Skill

1. In Home Assistant: **Settings → Devices & Services → Add Integration**
2. Search for **Alexa**
3. Follow the setup flow — it creates a skill in your Amazon account
4. Enable the **Home Assistant Alexa skill** in the Alexa app on your phone

Once that's done, you can say things like:
- "Alexa, turn on living room light"
- "Alexa, show front door camera on Echo Show"
- "Alexa, is the network secure?"

All of those go through Home Assistant, which means BRIXBY can trigger the same actions programmatically.

### 3. What BRIXBY Can Do Once Both Integrations Are Active

BRIXBY already connects to Home Assistant. With Eero + Alexa integrations in HA, these commands all work end-to-end:

| Command | What Happens |
|------------------------------------|-------------------------------------------|
| "Block the unknown device" | Adds to block list + notifies HA/Eero |
| "Turn off bedroom plug" | HA calls Alexa → plug turns off |
| "Show me who's home" | Lists devices currently on the Eero network |
| "Is the front door camera online?" | Checks HA entity status |
| "Secure the network" | Blocks all unknown devices via Eero |

---

## Potential Future Additions

- Direct Eero API calls from BRIXBY (bypass HA if low latency matters)
- Amazon Prime Video playback status in the dashboard
- Automatic presence detection based on device connections to Eero
- Smart routines combining Alexa, Eero, and custom automation logic

---

## Summary

The correct integration path is:

1. **Home Assistant** = the Amazon bridge (Eero + Alexa + all devices)
2. **BRIXBY** = the AI layer (profiles, learning, voice, automation logic)

This is how most production local smart home setups handle it. Trying to integrate Amazon directly into BRIXBY would duplicate work HA already does well.

Things that could be added on top of this:
- An "Amazon Status" card in the BRIXBY dashboard
- A one-click "Link Amazon Account" flow in BRIXBY settings
- Eero-specific device blocking directly in BRIXBY (usable even without HA, as a fallback)
