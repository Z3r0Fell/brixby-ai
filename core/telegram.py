"""Telegram integration — send messages, photos, inline-button approvals, and
the incoming webhook handler used by BRIXBY's rules engine.

Configured via state:
    tg_token, tg_chat, telegram_webhook_token
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

import httpx

from core.memory import load


TELEGRAM_API = "https://api.telegram.org/bot{token}/{method}"


async def _call(method: str, payload: Dict) -> Optional[Dict]:
    mem = load()
    token = mem.get("tg_token")
    if not token:
        return None
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.post(TELEGRAM_API.format(token=token, method=method),
                             json=payload)
            if r.status_code == 200:
                return r.json()
            print(f"Telegram {method} {r.status_code}: {r.text[:200]}")
    except Exception as e:
        print(f"Telegram {method} error: {e}")
    return None


async def _call_multipart(method: str, data: Dict, files: Dict) -> Optional[Dict]:
    """Send a multipart/form-data request (for photo/document uploads)."""
    mem = load()
    token = mem.get("tg_token")
    if not token:
        return None
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(
                TELEGRAM_API.format(token=token, method=method),
                data=data, files=files,
            )
            if r.status_code == 200:
                return r.json()
            print(f"Telegram {method} {r.status_code}: {r.text[:200]}")
    except Exception as e:
        print(f"Telegram {method} error: {e}")
    return None


async def send_telegram_message(text: str,
                                buttons: Optional[List[List[Dict]]] = None) -> bool:
    """Send a text message.  `buttons` is InlineKeyboardMarkup rows."""
    mem = load()
    chat_id = mem.get("tg_chat")
    if not chat_id:
        return False
    payload: Dict[str, Any] = {
        "chat_id": chat_id,
        "text": text[:4000],
        "parse_mode": "HTML",
    }
    if buttons:
        payload["reply_markup"] = {"inline_keyboard": buttons}
    res = await _call("sendMessage", payload)
    return bool(res and res.get("ok"))


async def send_approval_request(rule_name: str, approval_id: str,
                                actions: List[Dict]) -> bool:
    """Send a Yes/No approval message for a queued rule action batch.

    Telegram's callback_data field has a 64-byte limit, so we only stuff the
    approval_id in there — the webhook handler looks up the full request
    from `pending_approvals`.

    `approval_id` may already carry a prefix (e.g. "t:<uuid>" for tasks) — in
    that case the callback_data is used verbatim and the Yes/No buttons get
    matching "t:" / "n:" prefixes instead of "a:" / "d:".
    """
    action_lines = []
    for a in actions[:6]:
        t = a.get("type", "?")
        if t == "block":    action_lines.append(f"🚫 block <code>{a.get('target', '?')}</code>")
        elif t == "allow":  action_lines.append(f"✅ allow <code>{a.get('target', '?')}</code>")
        elif t == "announce": action_lines.append(f"📢 say: {a.get('text','')[:60]}")
        elif t == "ha_call_service": action_lines.append(f"🏠 {a.get('domain')}.{a.get('service')} → {a.get('entity_id','?')}")
        elif t == "telegram_notify": action_lines.append(f"💬 notify: {a.get('text','')[:60]}")
        elif t == "scan":   action_lines.append("🔎 network scan")
        elif t == "shell_command": action_lines.append(f"🖥 shell: <code>{str(a.get('summary', ''))[:120]}</code>")
        else:
            summary = a.get("summary") or t
            action_lines.append(f"• {summary}")

    # Task approvals come in with "t:<uuid>" — use matching approve/deny prefixes.
    if approval_id.startswith("t:"):
        approve_cb = approval_id
        deny_cb = "n:" + approval_id.split(":", 1)[1]
    else:
        approve_cb = f"a:{approval_id}"
        deny_cb = f"d:{approval_id}"

    text = (f"⚠️ <b>BRIXBY wants approval</b>\n"
            f"Rule: <i>{rule_name}</i>\n\n" + "\n".join(action_lines) +
            "\n\nApprove within 10 minutes or it expires.")
    buttons = [[
        {"text": "✅ Approve", "callback_data": approve_cb},
        {"text": "❌ Deny",    "callback_data": deny_cb},
    ]]
    return await send_telegram_message(text, buttons)


async def answer_callback(callback_id: str, text: str = "") -> None:
    """Acknowledge a button tap so Telegram dismisses the spinner."""
    await _call("answerCallbackQuery", {
        "callback_query_id": callback_id, "text": text[:180],
    })


async def edit_message_text(chat_id: Any, message_id: int, text: str) -> None:
    await _call("editMessageText", {
        "chat_id": chat_id, "message_id": message_id, "text": text,
        "parse_mode": "HTML",
    })


async def send_photo(caption: str, photo_path: Optional[str] = None,
                     photo_url: Optional[str] = None,
                     buttons: Optional[List[List[Dict]]] = None) -> bool:
    """Send a photo with caption.  Accepts a local file path or a public URL."""
    mem = load()
    chat_id = mem.get("tg_chat")
    if not chat_id:
        return False
    markup = {"inline_keyboard": buttons} if buttons else None

    if photo_path:
        try:
            with open(photo_path, "rb") as f:
                img_bytes = f.read()
            data: Dict[str, Any] = {
                "chat_id": str(chat_id),
                "caption": caption[:1024],
                "parse_mode": "HTML",
            }
            if markup:
                data["reply_markup"] = json.dumps(markup)
            files = {"photo": ("snapshot.jpg", img_bytes, "image/jpeg")}
            res = await _call_multipart("sendPhoto", data, files)
            return bool(res and res.get("ok"))
        except Exception as e:
            print(f"Telegram sendPhoto (file) error: {e}")
            return False

    if photo_url:
        payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "photo": photo_url,
            "caption": caption[:1024],
            "parse_mode": "HTML",
        }
        if markup:
            payload["reply_markup"] = markup
        res = await _call("sendPhoto", payload)
        return bool(res and res.get("ok"))

    return False


async def send_emergency_alert(title: str, body: str,
                               approval_id: Optional[str] = None,
                               photo_path: Optional[str] = None,
                               extra_buttons: Optional[List[Dict]] = None) -> bool:
    """Send a high-priority emergency alert with action buttons.

    Used by the guardian system for fall detection, offline family member alerts,
    and unknown device notifications.  Buttons always include Acknowledge.
    """
    text = f"🚨 <b>{title}</b>\n\n{body}"
    buttons_row: List[Dict] = []
    if extra_buttons:
        buttons_row.extend(extra_buttons)
    if approval_id:
        buttons_row.append({"text": "✅ Handled", "callback_data": f"ack:{approval_id}"})
    buttons_row.append({"text": "📋 Details", "callback_data": "ack:info"})
    markup = [buttons_row] if buttons_row else None

    if photo_path:
        return await send_photo(text, photo_path=photo_path, buttons=markup)
    return await send_telegram_message(text, markup)


async def set_webhook(base_url: str, webhook_token: str) -> Dict:
    """Tell Telegram to POST updates to our webhook URL."""
    url = f"{base_url.rstrip('/')}/api/telegram/webhook/{webhook_token}"
    res = await _call("setWebhook", {"url": url,
                                     "allowed_updates": ["message", "callback_query"]})
    return res or {"ok": False, "error": "no response"}


async def delete_webhook() -> Dict:
    res = await _call("deleteWebhook", {})
    return res or {"ok": False}
