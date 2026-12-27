from __future__ import annotations

import asyncio
import html
import logging
import time
from typing import Awaitable, Callable

from .config import Settings
from .db import Database
from .security import sanitize
from .telegram_client import TelegramBot, TelegramError

logger = logging.getLogger("marketotify.telegram_control")

RestartHook = Callable[[], Awaitable[None]]
PollHook = Callable[[], Awaitable[None]]


def main_menu() -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": "📊 Статус системы", "callback_data": "menu_status"},
                {"text": "🔵 FunPay", "callback_data": "menu_funpay"},
            ],
            [
                {"text": "🟣 PlayerOK", "callback_data": "menu_playerok"},
                {"text": "⚙️ Настройки", "callback_data": "menu_settings"},
            ],
            [
                {"text": "📈 Статистика", "callback_data": "menu_stats"},
                {"text": "🔔 Проверить уведомления", "callback_data": "menu_check"},
            ],
            [{"text": "🔄 Перезапустить подключение", "callback_data": "menu_restart"}],
        ]
    }


class TelegramControlBot:
    """Управление программой из Telegram (только разрешённые ID)."""

    def __init__(
        self,
        settings: Settings,
        db: Database,
        bot: TelegramBot,
        *,
        restart_hook: RestartHook | None = None,
        poll_hook: PollHook | None = None,
    ):
        self.settings = settings
        self.db = db
        self.bot = bot
        self.restart_hook = restart_hook
        self.poll_hook = poll_hook
        self.started_at = time.time()

    # --- доступ ---
    def _is_admin(self, user_id: object) -> bool:
        return type(user_id) is int and user_id in self.settings.admin_ids

    # --- тексты ---
    def _status_text(self) -> str:
        s = self.db.stats()
        lines = [
            "📊 <b>Статус системы</b>",
            "",
            f"Пауза уведомлений: <b>{'включена' if s['paused'] else 'выключена'}</b>",
            f"Аптайм: {int(time.time() - self.started_at)} сек",
            "",
        ]
        for h in self.db.all_health():
            last_ok = h.get("last_ok_at")
            last_ok_text = time.strftime("%H:%M:%S", time.localtime(last_ok)) if last_ok else "—"
            lines.append(
                f"{html.escape(h['marketplace'])}: <b>{html.escape(h['status'])}</b> "
                f"(последний успех: {last_ok_text}, ошибок подряд: {h['consecutive_errors']})"
            )
            if h.get("last_error"):
                lines.append(f"  Ошибка: {html.escape(sanitize(h['last_error'])[:160])}")
        lines += [
            "",
            f"В очереди: {s['outbox_queued']}, отправлено: {s['outbox_sent']}, "
            f"неопределённых: {s['outbox_unknown']}, провалено: {s['outbox_failed']}",
        ]
        return "\n".join(lines)

    def _marketplace_text(self, name: str) -> str:
        label = "🔵 FunPay" if name == "funpay" else "🟣 PlayerOK"
        enabled = self.settings.funpay_enabled if name == "funpay" else self.settings.playerok_enabled
        if not enabled:
            return f"{label}\n\nМодуль отключён в настройках."
        h = self.db.get_health(name)
        if not h:
            return f"{label}\n\n⏳ Ещё не выполнялся первый опрос."
        lines = [
            f"{label}",
            "",
            f"Статус: <b>{html.escape(h['status'])}</b>",
            f"Ошибок подряд: {h['consecutive_errors']}",
        ]
        if h.get("last_ok_at"):
            lines.append("Последний успешный опрос: " + time.strftime("%d.%m.%Y %H:%M:%S", time.localtime(h["last_ok_at"])))
        if h.get("last_error"):
            lines.append("Последняя ошибка: " + html.escape(sanitize(h["last_error"])[:200]))
        return "\n".join(lines)

    def _stats_text(self) -> str:
        s = self.db.stats()
        return "\n".join(
            [
                "📈 <b>Статистика</b>",
                "",
                f"Всего событий обработано: {s['seen_total']}",
                f"  FunPay: {s['seen_funpay']}",
                f"  PlayerOK: {s['seen_playerok']}",
                f"Уведомлений отправлено: {s['outbox_sent']}",
                f"В очереди: {s['outbox_queued']}",
                f"Неопределённый результат: {s['outbox_unknown']}",
                f"Провалено: {s['outbox_failed']}",
                *([f"Slack: отправлено {s['slack_sent']}, очередь {s['slack_queued']}, неизвестно {s['slack_unknown']}, ошибок {s['slack_failed']}"] if self.settings.slack_enabled else []),
                f"Пауза: {'да' if s['paused'] else 'нет'}",
            ]
        )

    def _settings_text(self) -> str:
        s = self.db.stats()
        return (
            "⚙️ <b>Настройки</b>\n\n"
            + html.escape(self.settings.summary()).replace("\n", "\n")
            + f"\nПауза уведомлений: {'включена' if s['paused'] else 'выключена'}"
            + "\n\nИзменение настроек — через .env и перезапуск сервиса."
        )

    def _errors_text(self) -> str:
        errors = self.db.recent_errors(10)
        if not errors:
            return "Ошибок не зафиксировано."
        lines = ["⚠️ <b>Последние ошибки</b>", ""]
        for e in errors:
            when = time.strftime("%H:%M:%S", time.localtime(e["at"]))
            lines.append(
                f"{when} [{html.escape(e['stage'])}] {html.escape(sanitize(e['message'])[:180])}"
            )
        return "\n".join(lines)

    # --- обработка команд ---
    async def _send(self, chat_id: int, text: str, markup: dict | None = None) -> None:
        try:
            await self.bot.send_message(chat_id, text, reply_markup=markup)
        except TelegramError as exc:
            logger.warning("Не удалось отправить ответ в Telegram: %s", sanitize(exc))

    async def handle_message(self, msg: dict) -> None:
        chat = msg.get("chat") or {}
        sender = msg.get("from") or {}
        chat_id = chat.get("id")
        if not self._is_admin(sender.get("id")) or type(chat_id) is not int:
            return
        text = str(msg.get("text") or "").strip()
        if not text.startswith("/"):
            await self._send(chat_id, "Главное меню:", main_menu())
            return
        command = text.split()[0].split("@")[0].lower()

        if command == "/start":
            await self._send(chat_id, "👋 Главное меню управления уведомлениями:", main_menu())
        elif command == "/status":
            await self._send(chat_id, self._status_text(), main_menu())
        elif command == "/funpay":
            await self._send(chat_id, self._marketplace_text("funpay"), main_menu())
        elif command == "/playerok":
            await self._send(chat_id, self._marketplace_text("playerok"), main_menu())
        elif command == "/test":
            self.db.enqueue_test("✅ <b>Тестовое уведомление</b>\n\nTelegram-доставка работает.")
            await self._send(chat_id, "Тестовое уведомление поставлено в очередь отправки.")
        elif command == "/stats":
            await self._send(chat_id, self._stats_text(), main_menu())
        elif command == "/settings":
            await self._send(chat_id, self._settings_text(), main_menu())
        elif command == "/pause":
            self.db.set_paused(True)
            await self._send(chat_id, "⏸ Уведомления о сообщениях приостановлены. Очередь продолжает накапливаться.", main_menu())
        elif command == "/resume":
            self.db.set_paused(False)
            await self._send(chat_id, "▶️ Уведомления возобновлены. Очередь будет отправлена.", main_menu())
        elif command == "/errors":
            await self._send(chat_id, self._errors_text(), main_menu())
        elif command == "/restart":
            if self.restart_hook:
                asyncio.create_task(self.restart_hook())
            await self._send(chat_id, "🔄 Перезапуск модулей площадок инициирован.", main_menu())
        else:
            await self._send(chat_id, "Неизвестная команда. Нажмите «Статус системы» или /start.", main_menu())

    async def handle_callback(self, cb: dict) -> None:
        sender = cb.get("from") or {}
        data = str(cb.get("data") or "")
        cb_id = str(cb.get("id") or "")
        message = cb.get("message") or {}
        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        if not self._is_admin(sender.get("id")) or type(chat_id) is not int:
            await self.bot.answer_callback(cb_id, "Доступ запрещён")
            return

        actions = {
            "menu_status": self._status_text,
            "menu_funpay": lambda: self._marketplace_text("funpay"),
            "menu_playerok": lambda: self._marketplace_text("playerok"),
            "menu_settings": self._settings_text,
            "menu_stats": self._stats_text,
        }
        if data in actions:
            await self.bot.answer_callback(cb_id)
            await self._send(chat_id, actions[data](), main_menu())
        elif data == "menu_check":
            await self.bot.answer_callback(cb_id, "Проверяю...")
            if self.poll_hook:
                asyncio.create_task(self.poll_hook())
            await self._send(chat_id, "🔔 Ручная проверка чатов запущена. Новые сообщения придут отдельными уведомлениями.", main_menu())
        elif data == "menu_restart":
            await self.bot.answer_callback(cb_id, "Перезапускаю...")
            if self.restart_hook:
                asyncio.create_task(self.restart_hook())
            await self._send(chat_id, "🔄 Перезапуск модулей площадок инициирован.", main_menu())
        else:
            await self.bot.answer_callback(cb_id)

    # --- long polling ---
    async def run(self, stop_event: asyncio.Event) -> None:
        offset_raw = self.db.get_meta("telegram_offset", "0") or "0"
        try:
            offset = int(offset_raw)
        except ValueError:
            offset = 0
        backoff = 5.0
        while not stop_event.is_set():
            try:
                updates = await self.bot.get_updates(offset, timeout=25)
                backoff = 5.0
            except TelegramError as exc:
                logger.warning("getUpdates недоступен: %s", sanitize(exc))
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(backoff * 2, 60)
                continue
            for update in updates:
                if not isinstance(update, dict):
                    continue
                uid = update.get("update_id")
                if type(uid) is int:
                    offset = uid + 1
                    self.db.set_meta("telegram_offset", str(offset))
                try:
                    if isinstance(update.get("message"), dict):
                        await self.handle_message(update["message"])
                    elif isinstance(update.get("callback_query"), dict):
                        await self.handle_callback(update["callback_query"])
                except Exception:  # управление не должно ронять приём уведомлений
                    logger.exception("Ошибка обработки Telegram update")
