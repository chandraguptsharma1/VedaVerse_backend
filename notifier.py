"""Unified notification sender supporting Telegram Bot API and WhatsApp (CallMeBot or Meta Cloud API)."""

from __future__ import annotations

import logging
import re

import httpx

from config import get_settings

logger = logging.getLogger("virtual_ai_office.notifier")


def _strip_html(text: str) -> str:
    clean = re.sub(r"</?b>", "*", text)
    clean = re.sub(r"<[^>]+>", "", clean)
    return clean.strip()


async def send_telegram_alert(message: str) -> bool:
    """Backward-compatible helper that sends to Telegram AND any configured WhatsApp channel."""
    tg_ok = await _send_telegram(message)
    wa_ok = await send_whatsapp_alert(_strip_html(message))
    return tg_ok or wa_ok


async def _send_telegram(message: str) -> bool:
    settings = get_settings()
    token = (settings.TELEGRAM_BOT_TOKEN or "").strip()
    chat_id = (settings.TELEGRAM_CHAT_ID or "").strip()
    if not token or not chat_id:
        return False

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(
                url,
                json={
                    "chat_id": chat_id,
                    "text": message,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
            )
            if resp.status_code == 200:
                return True
            logger.warning("Telegram API returned %s: %s", resp.status_code, resp.text)
    except Exception as exc:
        logger.warning("Telegram alert failed: %r", exc)
    return False


async def send_whatsapp_alert(message: str) -> bool:
    """Send a WhatsApp update via CallMeBot (free personal API) or Meta WhatsApp Cloud API."""
    settings = get_settings()

    # Option 1: CallMeBot (free, zero-setup personal WhatsApp alerts)
    phone = (settings.WHATSAPP_PHONE or "").strip()
    cm_key = (settings.CALLMEBOT_API_KEY or "").strip()
    if phone and cm_key:
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(
                    "https://api.callmebot.com/whatsapp.php",
                    params={"phone": phone, "text": message, "apikey": cm_key},
                )
                if resp.status_code == 200:
                    return True
                logger.warning("CallMeBot returned %s: %s", resp.status_code, resp.text)
        except Exception as exc:
            logger.warning("CallMeBot WhatsApp alert failed: %s", exc)

    # Option 2: Meta WhatsApp Cloud API (official)
    wa_token = (settings.WHATSAPP_CLOUD_TOKEN or "").strip()
    wa_phone_id = (settings.WHATSAPP_PHONE_NUMBER_ID or "").strip()
    wa_to = (settings.WHATSAPP_TO_NUMBER or "").strip()
    if wa_token and wa_phone_id and wa_to:
        url = f"https://graph.facebook.com/v20.0/{wa_phone_id}/messages"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {wa_token}"},
                    json={
                        "messaging_product": "whatsapp",
                        "to": wa_to.lstrip("+"),
                        "type": "text",
                        "text": {"body": message},
                    },
                )
                if 200 <= resp.status_code < 300:
                    return True
                logger.warning("Meta WhatsApp API returned %s: %s", resp.status_code, resp.text)
        except Exception as exc:
            logger.warning("Meta WhatsApp alert failed: %s", exc)

    return False
