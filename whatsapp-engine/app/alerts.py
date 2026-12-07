"""Hot-lead alerts over Telegram or a generic webhook.

Both are optional and both are best-effort: a failure here is logged, never
raised, because losing an alert is annoying while losing the reply itself
would be a data problem. Secrets are read from settings and never logged.
"""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from .config import get_settings
from .models import Lead, Message, MessageDirection, MessageStatus
from .safety import display_phone

log = logging.getLogger("wa.alerts")


def _text(lead: Lead, reply: str, intent: str) -> str:
    parts = [
        "HOT LEAD (WhatsApp)",
        f"{lead.business_name or 'Unknown business'}"
        + (f" - {lead.city}" if lead.city else ""),
        f"{display_phone(lead.phone)}",
        f"Intent: {intent}",
        f"They said: {reply[:200]}",
    ]
    if lead.preview_url:
        parts.append(f"Preview: {lead.preview_url}")
    return "\n".join(parts)


async def _send_telegram(text: str, token: str, chat_id: str) -> bool:
    import httpx

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.post(
            url, json={"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
        )
    if response.status_code >= 400:
        log.warning("telegram alert failed: %s", response.status_code)
        return False
    return True


async def _send_webhook(text: str, url: str) -> bool:
    import httpx

    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.post(url, json={"text": text, "type": "hot_lead"})
    return response.status_code < 400


def notify_hot_lead(db: Session, lead: Lead, reply: str, intent: str) -> None:
    """Fire-and-forget alert. Safe to call from a sync request handler."""
    settings = get_settings()
    text = _text(lead, reply, intent)

    if settings.telegram_bot_token and settings.telegram_chat_id:
        _run(_send_telegram(text, settings.telegram_bot_token, settings.telegram_chat_id))
    if settings.hot_lead_webhook_url:
        _run(_send_webhook(text, settings.hot_lead_webhook_url))
    if not (settings.telegram_bot_token or settings.hot_lead_webhook_url):
        log.info("hot lead (no alert channel configured): %s", lead.phone)


def _run(coro) -> None:
    """Run one async alert, whether or not an event loop is already running."""
    import asyncio

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(coro)
        return
    # Inside the worker's loop: schedule and move on rather than blocking.
    loop.create_task(coro)


def conversation(db: Session, lead: Lead) -> list[Message]:
    """Every message with this lead, oldest first, for the chat-style inbox."""
    from sqlalchemy import select

    return list(
        db.execute(
            select(Message)
            .where(Message.lead_id == lead.id)
            .order_by(Message.created_at, Message.id)
        ).scalars().all()
    )
