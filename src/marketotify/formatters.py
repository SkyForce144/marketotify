from __future__ import annotations

import html
from datetime import datetime, timedelta, timezone

from .models import IncomingMessage

MAX_TEXT_CHARS = 4096
_MESSAGE_BUDGET = 2800


def _tz(offset_hours: float) -> timezone:
    return timezone(timedelta(hours=offset_hours))


def format_time(ts: float, offset_hours: float) -> str:
    return datetime.fromtimestamp(ts, _tz(offset_hours)).strftime("%d.%m.%Y %H:%M:%S")


def _truncate(text: str, limit: int = _MESSAGE_BUDGET) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def format_message(event: IncomingMessage, offset_hours: float) -> str:
    """HTML-формат для Telegram (parse_mode=HTML), экранирование обязательно."""
    if event.marketplace == "funpay":
        header = "🔵 <b>FUNPAY — НОВОЕ СООБЩЕНИЕ</b>"
    elif event.marketplace == "playerok":
        header = "🟣 <b>PLAYEROK — НОВОЕ СООБЩЕНИЕ</b>"
    else:
        header = f"<b>{html.escape(event.marketplace.upper())} — НОВОЕ СООБЩЕНИЕ</b>"

    lines = [header, ""]
    lines.append(f"👤 Отправитель: <b>{html.escape(event.sender_name or '—')}</b>")
    if event.item_name:
        lines.append(f"🛍 Товар: {html.escape(event.item_name)}")
    if event.order_id:
        lines.append(f"🧾 Заказ: {html.escape(str(event.order_id))}")
    lines.append("")
    lines.append("💬 Сообщение:")
    lines.append(html.escape(_truncate(event.text or "(без текста)")))
    if event.attachments:
        lines.append("")
        lines.append("📎 Вложения:")
        for url in event.attachments[:3]:
            lines.append(html.escape(url))
    lines.append("")
    lines.append(f"🕒 Время: {format_time(event.timestamp, offset_hours)}")

    text = "\n".join(lines)
    if len(text) > MAX_TEXT_CHARS:
        text = text[: MAX_TEXT_CHARS - 1].rstrip() + "…"
    return text


def payload_for_event(event: IncomingMessage, offset_hours: float) -> dict:
    return {
        "text": format_message(event, offset_hours),
        "url": event.chat_url,
        "kind": "message",
        "marketplace": event.marketplace,
        "sender_name": event.sender_name,
        "chat_id": event.chat_id,
        "message_id": event.message_id,
    }
