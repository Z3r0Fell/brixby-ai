# Custom Alexa Skill for BRIXBY ("Alexa, ask Brixby...")

## Reality Check First

Amazon does not allow custom wake words. There is no way to make an Echo respond to "Hey Brixby" or "Brixby, [command]" the way it responds to "Alexa."

The standard approach — and what most people use — is invocation via the skill name:

- "Alexa, ask Brixby who is on the network"
- "Alexa, tell Brixby to block the unknown device"
- "Alexa, ask Brixby if everything is secure"

---

## Creating the Skill

### Step 1: Create the Skill in Amazon Developer Console

1. Go to https://developer.amazon.com/alexa/console/ask
2. Click **Create Skill**
3. Skill name: `Brixby`
4. Model: **Custom**
5. Hosting: **Provision your own** (BRIXBY runs locally; use ngrok or a tunnel to expose it)
6. Click **Create Skill**

### Step 2: Set the Invocation Name

In the skill builder:
- **Invocation** → set **Invocation Name** to: `brixby`

This is what makes "Alexa, ask brixby..." work.

### Step 3: Create Intents

Create one intent called `BrixbyIntent`. Paste this into the JSON editor:

```json
{
  "interactionModel": {
    "languageModel": {
      "invocationName": "brixby",
      "intents": [
        {
          "name": "BrixbyIntent",
          "samples": [
            "who is on the network",
            "block the unknown device",
            "is everything secure",
            "turn off the living room plug",
            "show the front door camera",
            "scan the network",
            "{command}"
          ],
          "slots": [
            {
              "name": "command",
              "type": "AMAZON.SearchQuery"
            }
          ]
        },
        {
          "name": "AMAZON.HelpIntent",
          "samples": []
        },
        {
          "name": "AMAZON.CancelIntent",
          "samples": []
        },
        {
          "name": "AMAZON.StopIntent",
          "samples": []
        }
      ]
    }
  }
}
```

### Step 4: Set the Endpoint

Alexa needs a public HTTPS URL to send requests to. ngrok is the easiest option for local development.

1. Install ngrok: https://ngrok.com/
2. Start a tunnel:
   ```bash
   ngrok http 8000
   ```
3. Copy the `https://xxxx.ngrok.io` URL
4. In the Alexa console, go to **Endpoint** and paste:
   ```
   https://xxxx.ngrok.io/alexa
   ```

### Step 5: Add the `/alexa` Endpoint to BRIXBY

The backend needs a route to handle incoming Alexa requests:

```python
@router.post("/alexa")
async def alexa_skill(request: dict):
    intent = request.get("request", {}).get("intent", {})
    command = intent.get("slots", {}).get("command", {}).get("value", "")

    result = await chat(command, profile="admin")

    return {
        "version": "1.0",
        "response": {
            "outputSpeech": {
                "type": "PlainText",
                "text": result["response"]
            },
            "shouldEndSession": True
        }
    }
```

---

## Choosing an Approach

There are two paths to Alexa integration:

**Option A — Custom "Brixby" skill** (this guide)
More setup, more control. You own the full intent model and can extend it however you want. Best if you want deep integration with BRIXBY-specific commands.

**Option B — Home Assistant's built-in Alexa integration**
Much faster to set up. HA handles the Alexa side; BRIXBY connects through HA. See `AMAZON_INTEGRATION.md` for details.

Option B is the better starting point if you haven't already gone through the HA setup. The custom skill makes more sense once you have a clear picture of what commands you actually want to expose.
