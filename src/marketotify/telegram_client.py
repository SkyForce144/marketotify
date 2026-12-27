from __future__ import annotations

import asyncio
import logging

import httpx

from .security import sanitize

logger = logging.getLogger("marketotify.telegram")


class TelegramError(RuntimeError):
    def __init__(self, message: str, *, retry_after: float | None = None, unknown: bool = False):
        super().__init__(message)
        self.retry_after = retry_after
        # unknown=True: запрос мог быть доставлен, но ответ не получен (таймаут).
        self.unknown = unknown


class TelegramRateLimited(TelegramError):
    pass


class TelegramBot:
    """Тонкий клиент официального Telegram Bot API поверх httpx.

    Прямой Bot API (без aiogram) выбран ради лёгкости на Termux/маленьких VPS:
    один httpx-клиент, long polling getUpdates, sendMessage с кнопками.
    """

    def __init__(self, token: str, *, transport: httpx.AsyncBaseTransport | None = None, timeout: float = 30.0):
        self._token = token
        self._client = httpx.AsyncClient(
            base_url=f"https://api.telegram.org/bot{token}/",
            timeout=timeout,
            transport=transport,
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def _call(self, method: str, payload: dict) -> object:
        try:
            resp = await self._client.post(method, json=payload)
        except httpx.TimeoutException as exc:
            raise TelegramError("Таймаут Telegram API", unknown=True) from exc
        except httpx.HTTPError as exc:
            raise TelegramError(f"Сетевая ошибка Telegram: {type(exc).__name__}") from exc

        try:
            data = resp.json()
        except ValueError:
            if resp.status_code >= 500:
                raise TelegramError(f"Telegram HTTP {resp.status_code}")
            raise TelegramError(f"Некорректный ответ Telegram (HTTP {resp.status_code})")
        if not isinstance(data, dict):
            raise TelegramError("Некорректный ответ Telegram")
        if resp.status_code == 429 or data.get("error_code") == 429:
            params = data.get("parameters") or {}
            retry_after = params.get("retry_after")
            raise TelegramRateLimited(
                sanitize(data.get("description") or "Too Many Requests"),
                retry_after=float(retry_after) if retry_after is not None else None,
            )
        if resp.status_code != 200 or data.get("ok") is not True:
            raise TelegramError(sanitize(data.get("description") or f"HTTP {resp.status_code}"))
        return data.get("result")

    async def get_me(self) -> dict:
        result = await self._call("getMe", {})
        return result if isinstance(result, dict) else {}

    async def get_updates(self, offset: int, timeout: int = 25) -> list[dict]:
        # Таймаут httpx должен превышать long-poll интервал.
        result = await self._call(
            "getUpdates",
            {"offset": offset, "timeout": timeout, "allowed_updates": ["message", "callback_query"]},
        )
        return result if isinstance(result, list) else []

    async def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        url_button_text: str | None = None,
        url: str | None = None,
        reply_markup: dict | None = None,
    ) -> int | None:
        payload: dict = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        elif url:
            payload["reply_markup"] = {
                "inline_keyboard": [[{"text": url_button_text or "Открыть чат", "url": url}]]
            }
        result = await self._call("sendMessage", payload)
        if isinstance(result, dict) and isinstance(result.get("message_id"), int):
            return result["message_id"]
        return None

    async def answer_callback(self, callback_query_id: str, text: str = "") -> None:
        try:
            await self._call("answerCallbackQuery", {"callback_query_id": callback_query_id, "text": text[:200]})
        except TelegramError:
            logger.debug("Не удалось подтвердить callback_query")
