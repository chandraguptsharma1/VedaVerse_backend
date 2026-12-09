"""Optional Telegram Bot API notifier for high-ROI opportunities and live sales."""

from __future__ import annotations

import logging
import httpx

from config import get_settings

logger = logging.getLogger("virtual_ai_office.notifier")


async def send_telegram_alert(message: str) -> bool:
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
        logger.warning("Telegram alert failed: %s", exc)
    return False
