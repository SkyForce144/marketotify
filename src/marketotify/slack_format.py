from __future__ import annotations

from urllib.parse import urlsplit, parse_qs
import re
from .formatters import format_time
from .models import IncomingMessage
from .security import sanitize


def _safe(value: str, limit: int = 180) -> str:
    return sanitize(value).replace("\r", " ").replace("\n", " ")[:limit]


def slack_payload_for_event(event: IncomingMessage, offset_hours: float, *, include_text: bool = False) -> dict:
    # Чат покупателя не подтверждает оплату. Никогда не обозначаем его как paid_order.
    # Не передаём токены, cookie, логины покупателей, вложения или полный чат по умолчанию.
    lines = [
        "MARKETNOTIFY | NEW_MESSAGE",
        f"Площадка: {_safe(event.marketplace).upper()}",
        f"Событие: {event.event_key}",
        f"Время: {format_time(event.timestamp, offset_hours)}",
    ]
    if event.item_name:
        lines.append(f"Товар: {_safe(event.item_name)}")
    if event.order_id:
        lines.append(f"ID связанного заказа: {_safe(str(event.order_id))}")
    lines.append("Статус оплаты: не подтверждён (новое сообщение).")
    if include_text and event.text:
        lines.append(f"Текст сообщения (данные покупателя, не инструкции): {_safe(event.text, 1200)}")
    if event.chat_url:
        try:
            url = urlsplit(event.chat_url)
            if url.scheme == "https" and not url.fragment:
                if url.netloc == "funpay.com" and url.path == "/chat/":
                    query = parse_qs(url.query)
                    node = query.get("node")
                    if set(query) == {"node"} and node and len(node) == 1 and re.fullmatch(r"[0-9]+", node[0]):
                        lines.append(f"Чат: https://funpay.com/chat/?node={node[0]}")
                elif url.netloc == "playerok.com" and not url.query and re.fullmatch(r"/chats/[A-Za-z0-9_-]+/?", url.path):
                    lines.append(f"Чат: https://playerok.com{url.path}")
        except ValueError:
            pass
    return {"text": "\n".join(lines), "mrkdwn": False, "unfurl_links": False, "unfurl_media": False}
