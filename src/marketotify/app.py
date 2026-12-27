from __future__ import annotations

import asyncio
import logging
import time

from .config import Settings
from .connectors.base import BaseConnector
from .connectors.funpay import FunPayConnector
from .connectors.playerok import PlayerOKConnector
from .db import Database
from .formatters import payload_for_event
from .models import AuthError, IncomingMessage, RateLimitError
from .security import sanitize
from .slack_client import SlackWebhook, SlackError
from .slack_format import slack_payload_for_event
from .telegram_client import TelegramBot, TelegramError, TelegramRateLimited
from .telegram_control import TelegramControlBot

logger = logging.getLogger("marketotify.app")


class EventManager:
    """Приём событий: catch-up фильтр, дедуп (в БД), постановка в outbox."""

    def __init__(self, settings: Settings, db: Database):
        self.settings = settings
        self.db = db

    def accept(self, event: IncomingMessage, *, baseline: bool = False) -> bool:
        if baseline or event.is_system:
            self.db.mark_seen(event)
            return False
        max_age = self.settings.catch_up_max_age
        if max_age and max_age > 0 and event.timestamp > 0:
            if time.time() - event.timestamp > max_age:
                self.db.mark_seen(event)
                return False
        payload = payload_for_event(event, self.settings.timezone_offset_hours)
        slack_payload = None
        if self.settings.slack_enabled:
            slack_payload = slack_payload_for_event(
                event, self.settings.timezone_offset_hours,
                include_text=self.settings.slack_include_message_text,
            )
        return self.db.accept_event(event, payload, slack_payload=slack_payload)


class Application:
    def __init__(self, settings: Settings, db: Database, bot: TelegramBot, *, slack: SlackWebhook | None = None):
        self.settings = settings
        self.db = db
        self.bot = bot
        self.slack = slack if slack is not None else (SlackWebhook(settings.slack_webhook_url) if settings.slack_enabled else None)
        self.events = EventManager(settings, db)
        self.connectors: dict[str, BaseConnector] = {}
        self._stop = asyncio.Event()
        self._wake: dict[str, asyncio.Event] = {}
        self._degraded_warned: set[str] = set()
        self._error_since: dict[str, float] = {}

        if settings.funpay_enabled and settings.funpay_golden_key:
            self.connectors["funpay"] = FunPayConnector(
                db, self.events,
                golden_key=settings.funpay_golden_key,
                user_agent=settings.funpay_user_agent,
            )
        if settings.playerok_enabled and settings.playerok_api_token:
            self.connectors["playerok"] = PlayerOKConnector(
                db, self.events,
                api_token=settings.playerok_api_token,
                page_size=settings.playerok_page_size,
            )
        for name in self.connectors:
            self._wake[name] = asyncio.Event()
        self.control = TelegramControlBot(
            settings, db, bot,
            restart_hook=self.restart_connectors,
            poll_hook=self.trigger_poll,
        )

    # --- hooks для Telegram ---
    async def restart_connectors(self) -> None:
        logger.info("Перезапуск модулей по команде администратора")
        for name, connector in self.connectors.items():
            try:
                await connector.reset()
            except Exception as exc:
                logger.warning("Сброс %s не удался: %s", name, sanitize(exc))
            self._wake[name].set()

    async def trigger_poll(self) -> None:
        for event in self._wake.values():
            event.set()

    def stop(self) -> None:
        self._stop.set()
        for event in self._wake.values():
            event.set()

    # --- outbox ---
    async def _drain_once(self) -> int:
        items = self.db.claim_due(limit=10, include_alerts=True)
        sent = 0
        for item in items:
            payload = item["payload"] if isinstance(item["payload"], dict) else {}
            text = str(payload.get("text") or "")
            url = payload.get("url") if isinstance(payload.get("url"), str) else None
            try:
                message_id = await self.bot.send_message(
                    self.settings.telegram_chat_id, text, url=url
                )
            except TelegramRateLimited as exc:
                delay = exc.retry_after if exc.retry_after is not None else 30.0
                self.db.reschedule(item["id"], delay, sanitize(exc))
                continue
            except TelegramError as exc:
                if exc.unknown:
                    # Ответ не получен: сообщение могло уйти. Не повторяем.
                    self.db.mark_unknown(item["id"], sanitize(exc))
                    logger.warning("Outbox #%s: неопределённый результат отправки", item["id"])
                    continue
                attempts = int(item.get("attempts") or 1)
                if attempts >= self.settings.outbox_max_attempts:
                    self.db.mark_failed(item["id"], sanitize(exc))
                    self.db.record_error(item.get("marketplace"), "telegram_send", sanitize(exc))
                else:
                    delay = min(2 ** attempts * 2, 300)
                    self.db.reschedule(item["id"], float(delay), sanitize(exc))
                continue
            self.db.mark_sent(item["id"], message_id, item.get("event_key"))
            sent += 1
        return sent

    async def _outbox_loop(self) -> None:
        while not self._stop.is_set():
            try:
                sent = await self._drain_once()
                if sent == 0:
                    await asyncio.wait_for(self._stop.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            except Exception as exc:
                logger.warning("Ошибка отправки очереди: %s", sanitize(exc))
                await asyncio.wait_for(self._stop.wait(), timeout=5.0)

    async def _drain_slack_once(self) -> int:
        if self.slack is None:
            return 0
        item = self.db.claim_slack_due()
        if not item:
            return 0
        key = item["event_key"]
        try:
            await self.slack.send(item["payload"])
        except SlackError as exc:
            if exc.retry_after is not None:
                self.db.slack_rate_limit(exc.retry_after)
            if exc.unknown:
                self.db.finish_slack(key, "unknown", str(exc))
            elif exc.permanent or item["attempts"] >= self.settings.outbox_max_attempts:
                self.db.finish_slack(key, "failed", str(exc))
                self.db.record_error(item["marketplace"], "slack_send", str(exc))
            else:
                delay = exc.retry_after if exc.retry_after is not None else min(2 ** item["attempts"] * 2, 300)
                self.db.finish_slack(key, "queued", str(exc), max(1, delay))
            return 0
        self.db.finish_slack(key, "sent")
        return 1

    async def _slack_loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self._drain_slack_once()
            except Exception as exc:
                logger.warning("Ошибка очереди Slack: %s", sanitize(exc))
            # Slack Incoming Webhooks: не чаще одного сообщения в секунду.
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                pass

    async def close_slack(self) -> None:
        if self.slack is not None:
            await self.slack.close()

    # --- коннекторы ---
    def _poll_interval(self, marketplace: str) -> float:
        if marketplace == "funpay":
            return max(1.0, self.settings.funpay_poll_interval)
        return max(1.0, self.settings.playerok_poll_interval)

    def _should_alert_recovery(self, prev_status: str | None, downtime: float) -> bool:
        """Алерт о восстановлении: только для auth-сбоев или длительных простоев."""
        if not prev_status or prev_status == "ok":
            return False
        if prev_status == "auth_failed":
            return True
        return downtime >= max(0.0, self.settings.recovery_alert_min_seconds)

    def _note_error_start(self, name: str) -> None:
        self._error_since.setdefault(name, time.time())

    async def _connector_loop(self, name: str, connector: BaseConnector) -> None:
        interval = self._poll_interval(name)
        wake = self._wake[name]
        consecutive = 0
        while not self._stop.is_set():
            delay = interval
            try:
                accepted = await connector.poll_once()
                prev = self.db.get_health(name)
                self.db.set_health(name, "ok", ok=True)
                self._degraded_warned.discard(name)
                downtime = time.time() - self._error_since.pop(name, time.time())
                if self._should_alert_recovery(prev.get("status") if prev else None, downtime):
                    self.db.enqueue_alert(
                        f"✅ Подключение {name.upper()} восстановлено. "
                        "Новые сообщения снова отслеживаются.",
                        marketplace=name,
                    )
                consecutive = 0
                if accepted:
                    logger.info("%s: новых сообщений принято: %d", name, accepted)
            except AuthError as exc:
                self._note_error_start(name)
                prev = self.db.get_health(name)
                self.db.set_health(name, "auth_failed", sanitize(exc))
                self.db.record_error(name, "auth", sanitize(exc))
                if not prev or prev.get("status") != "auth_failed":
                    self.db.enqueue_alert(
                        f"🔴 {name.upper()}: авторизация недействительна.\n"
                        f"Причина: {sanitize(exc)[:200]}\n"
                        "Обновите учётные данные в .env и перезапустите сервис "
                        "(или выполните /restart после обновления).",
                        marketplace=name,
                    )
                consecutive += 1
                delay = 60.0
            except RateLimitError as exc:
                self._note_error_start(name)
                consecutive += 1
                self.db.set_health(name, "rate_limited", sanitize(exc))
                self.db.record_error(name, "rate_limit", sanitize(exc))
                delay = exc.retry_after if exc.retry_after else min(interval * 4 * consecutive, 300.0)
            except Exception as exc:
                self._note_error_start(name)
                consecutive += 1
                self.db.set_health(name, "error", sanitize(f"{type(exc).__name__}: {exc}"))
                self.db.record_error(name, "poll", sanitize(f"{type(exc).__name__}: {exc}"))
                delay = min(interval * (2 ** min(consecutive, 6)), 300.0)
                logger.warning("%s: ошибка опроса: %s", name, sanitize(exc))

            wake.clear()
            try:
                await asyncio.wait_for(wake.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    # --- watchdog ---
    async def _watchdog_loop(self) -> None:
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=60.0)
            except asyncio.TimeoutError:
                pass
            if self._stop.is_set():
                break
            now = time.time()
            for name in self.connectors:
                health = self.db.get_health(name)
                if not health or health.get("status") != "ok":
                    continue
                last_ok = health.get("last_ok_at") or 0
                threshold = max(300.0, self._poll_interval(name) * 20)
                if now - last_ok > threshold and name not in self._degraded_warned:
                    self._degraded_warned.add(name)
                    self.db.record_error(name, "watchdog", "Давно не было успешного опроса")
                    logger.warning("Watchdog: %s не опрашивался %.0f сек", name, now - last_ok)

    # --- жизненный цикл ---
    async def run(self) -> None:
        logger.info("Запуск MarketNotify: коннекторов=%s", sorted(self.connectors))
        tasks = [
            asyncio.create_task(self._outbox_loop(), name="outbox"),
            asyncio.create_task(self.control.run(self._stop), name="telegram-control"),
            asyncio.create_task(self._watchdog_loop(), name="watchdog"),
        ]
        if self.slack is not None:
            self.db.recover_slack_inflight()
            tasks.append(asyncio.create_task(self._slack_loop(), name="slack-outbox"))
        for name, connector in self.connectors.items():
            tasks.append(asyncio.create_task(self._connector_loop(name, connector), name=f"connector-{name}"))
        try:
            await self._stop.wait()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for connector in self.connectors.values():
                close = getattr(connector, "close", None)
                if close:
                    try:
                        await close()
                    except Exception:
                        pass
