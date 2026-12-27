from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys

from .app import Application, EventManager
from .config import load_settings
from .connectors.funpay import FunPayConnector
from .connectors.playerok import PlayerOKConnector
from .db import Database
from .logging_setup import setup_logging
from .security import sanitize
from .slack_client import SlackWebhook, SlackError, valid_slack_webhook
from .telegram_client import TelegramBot, TelegramError

logger = logging.getLogger("marketotify.main")


async def _check_auth(settings) -> int:
    db = Database(settings.db_path)
    ok = True
    try:
        if settings.funpay_enabled and settings.funpay_golden_key:
            conn = FunPayConnector(db, EventManager(settings, db), golden_key=settings.funpay_golden_key, user_agent=settings.funpay_user_agent)
            try:
                name = await conn.check_auth()
                print(f"FunPay: OK (аккаунт: {name})")
            except Exception as exc:
                ok = False
                print(f"FunPay: ОШИБКА — {sanitize(exc)}")
            finally:
                await conn.close()
        if settings.playerok_enabled and settings.playerok_api_token:
            conn = PlayerOKConnector(db, EventManager(settings, db), api_token=settings.playerok_api_token, page_size=settings.playerok_page_size)
            try:
                name = await conn.check_auth()
                print(f"PlayerOK: OK (аккаунт: {name})")
            except Exception as exc:
                ok = False
                print(f"PlayerOK: ОШИБКА — {sanitize(exc)}")
            finally:
                await conn.close()
    finally:
        db.close()
    return 0 if ok else 1


async def _run_once(settings) -> int:
    db = Database(settings.db_path)
    bot = TelegramBot(settings.telegram_bot_token) if settings.telegram_bot_token else None
    app = Application(settings, db, bot)  # type: ignore[arg-type]
    try:
        total = 0
        for name, connector in app.connectors.items():
            try:
                count = await connector.poll_once()
                db.set_health(name, "ok", ok=True)
                print(f"{name}: новых уведомлений в очереди: {count}")
                total += count
            except Exception as exc:
                db.set_health(name, "error", sanitize(exc))
                print(f"{name}: ОШИБКА — {sanitize(exc)}")
        if bot is not None:
            sent = await app._drain_once()
            print(f"Отправлено в Telegram: {sent}")
        if app.slack is not None:
            db.recover_slack_inflight()
            sent = await app._drain_slack_once()
            print(f"Отправлено в Slack: {sent}")
        print(f"Итого новых: {total}")
        return 0
    finally:
        await app.close_slack()
        if bot:
            await bot.close()
        for connector in app.connectors.values():
            close = getattr(connector, "close", None)
            if close:
                await close()
        db.close()


async def _test_telegram(settings) -> int:
    if not settings.telegram_bot_token or not settings.telegram_chat_id:
        print("Задайте TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID в .env")
        return 1
    bot = TelegramBot(settings.telegram_bot_token)
    try:
        me = await bot.get_me()
        print(f"Бот: @{me.get('username')} ({me.get('first_name')})")
        mid = await bot.send_message(
            settings.telegram_chat_id,
            "✅ <b>Тестовое уведомление MarketNotify</b>\n\nДоставка в Telegram работает.",
        )
        print(f"Сообщение отправлено, message_id={mid}")
        return 0
    except TelegramError as exc:
        print(f"Ошибка Telegram: {sanitize(exc)}")
        return 1
    finally:
        await bot.close()


async def _test_slack(settings) -> int:
    if not settings.slack_enabled or not valid_slack_webhook(settings.slack_webhook_url):
        print("Задайте SLACK_ENABLED=true и SLACK_WEBHOOK_URL в .env")
        return 1
    client = SlackWebhook(settings.slack_webhook_url)
    try:
        await client.send({"text": "MARKETNOTIFY | TEST — доставка Slack работает. Это не заказ.", "mrkdwn": False,
                           "unfurl_links": False, "unfurl_media": False})
        print("Тестовое сообщение Slack принято (HTTP 200 ok).")
        return 0
    except SlackError as exc:
        print(f"Ошибка Slack: {sanitize(exc)}")
        return 1
    finally:
        await client.close()


async def _serve(settings) -> int:
    problems = settings.validate()
    if problems:
        for problem in problems:
            print(f"КОНФИГ: {problem}")
        return 2
    db = Database(settings.db_path)
    bot = TelegramBot(settings.telegram_bot_token)
    app = Application(settings, db, bot)

    loop = asyncio.get_running_loop()
    def _request_stop(*_args):
        logger.info("Получен сигнал остановки")
        app.stop()

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                loop.add_signal_handler(sig, _request_stop)
            except NotImplementedError:
                pass  # Windows: сигналы обрабатываются через KeyboardInterrupt ниже

    db.enqueue_alert("🟢 MarketNotify запущен. Мониторинг FunPay/PlayerOK активен.")
    try:
        await app.run()
    except KeyboardInterrupt:
        app.stop()
    finally:
        await app.close_slack()
        await bot.close()
        db.close()
    return 0


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="marketotify", description="Уведомления FunPay/PlayerOK в Telegram и Slack")
    parser.add_argument("--env", default=".env", help="Путь к .env (по умолчанию .env)")
    parser.add_argument("--check-config", action="store_true", help="Показать конфигурацию (секреты скрыты) и выйти")
    parser.add_argument("--check-auth", action="store_true", help="Проверить авторизацию площадок и выйти")
    parser.add_argument("--test-telegram", action="store_true", help="Отправить тестовое сообщение в Telegram и выйти")
    parser.add_argument("--test-slack", action="store_true", help="Отправить одно тестовое сообщение Slack и выйти")
    parser.add_argument("--once", action="store_true", help="Один цикл опроса + отправка очереди, затем выход")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    settings = load_settings(args.env)
    setup_logging(settings.log_dir, settings.log_level)

    if args.check_config:
        print(settings.summary())
        problems = settings.validate()
        if problems:
            print("\nПроблемы:")
            for problem in problems:
                print(f" - {problem}")
            return 1
        print("\nКонфигурация корректна.")
        return 0
    if args.check_auth:
        return asyncio.run(_check_auth(settings))
    if args.test_telegram:
        return asyncio.run(_test_telegram(settings))
    if args.test_slack:
        return asyncio.run(_test_slack(settings))
    if args.once:
        return asyncio.run(_run_once(settings))
    try:
        return asyncio.run(_serve(settings))
    except KeyboardInterrupt:
        return 0


def entrypoint() -> None:
    sys.exit(main())


if __name__ == "__main__":
    sys.exit(main())
