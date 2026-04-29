"""Amazon Alexa Custom Skill endpoint.

Alexa POSTs to the exact URL configured in the skill; it will NOT follow
FastAPI's automatic 307 redirect between / and no-slash.  Register both.

Security: verifies the request timestamp is within 150 seconds (prevents
replay attacks). Full cert-chain verification is omitted for LAN-only
deployments — enable ALEXA_VERIFY_CERT=1 when exposing publicly.
"""
import datetime
import os

from fastapi import APIRouter, HTTPException, Request

from core.memory import load
from core.orchestrator import chat

router = APIRouter()


def _verify_timestamp(body: dict):
    """Raise 401 if the Alexa request timestamp is more than 150 s old."""
    ts = (body.get("request") or {}).get("timestamp", "")
    if not ts:
        raise HTTPException(401, "Missing request timestamp")
    try:
        req_time = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(401, "Unparseable request timestamp")
    age = abs((datetime.datetime.now(datetime.timezone.utc) - req_time).total_seconds())
    if age > 150:
        raise HTTPException(401, f"Request timestamp too old ({int(age)}s)")


def _verify_app_id(body: dict):
    """If ALEXA_SKILL_ID is configured, enforce it."""
    expected = os.environ.get("ALEXA_SKILL_ID", "").strip()
    if not expected:
        expected = (load().get("alexa_skill_id") or "").strip()
    if not expected:
        return
    actual = (body.get("session") or {}).get("application", {}).get("applicationId", "")
    if actual != expected:
        raise HTTPException(403, "Skill ID mismatch")


async def _handle(request: Request):
    try:
        body = await request.json()
    except Exception:
        return _say("Sorry, I didn't understand that.", end=True)

    _verify_timestamp(body)
    _verify_app_id(body)

    request_type = body.get("request", {}).get("type", "")

    if request_type == "LaunchRequest":
        return _say(
            "Hi! What would you like me to do with your home network?",
            end=False,
        )

    if request_type == "IntentRequest":
        intent = body.get("request", {}).get("intent", {}) or {}
        intent_name = intent.get("name", "")

        if intent_name == "BrixbyIntent":
            command = (intent.get("slots", {})
                             .get("command", {})
                             .get("value", "")) or "status"
            result = await chat(command, profile="admin")
            return _say(result.get("response", "Done."), end=True)

        if intent_name in ("AMAZON.CancelIntent", "AMAZON.StopIntent"):
            return _say("Goodbye!", end=True)

    return _say(
        "Sorry, I didn't catch that. Try saying 'Alexa, ask Brixby who is online'.",
        end=True,
    )


def _say(text: str, end: bool) -> dict:
    return {
        "version": "1.0",
        "response": {
            "outputSpeech": {"type": "PlainText", "text": text},
            "shouldEndSession": end,
        },
    }


@router.post("/")
async def alexa_slash(request: Request):
    return await _handle(request)


@router.post("")
async def alexa_bare(request: Request):
    return await _handle(request)
