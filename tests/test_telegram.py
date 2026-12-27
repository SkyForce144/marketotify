import asyncio

import httpx

from marketotify.security import mask_secret, sanitize
from marketotify.telegram_client import TelegramBot, TelegramRateLimited
from marketotify.telegram_control import TelegramControlBot


def test_sanitize_and_mask():
    token = "123456:" + "a" * 35
    text = sanitize(f"url https://api.telegram.org/bot{token}/sendMessage golden_key=secret123 Bearer abc plk_xyz")
    assert token not in text
    assert "secret123" not in text
    assert mask_secret("123456:" + "a" * 35).startswith("1234")


def make_bot(handler):
    return TelegramBot("123456:" + "a" * 35, transport=httpx.MockTransport(handler))


def test_send_message_ok():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = request.url
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 42}})

    bot = make_bot(handler)

    async def run():
        mid = await bot.send_message(4242, "hi", url="https://example.com")
        await bot.close()
        return mid

    assert asyncio.run(run()) == 42
    assert seen["url"].path.endswith("/sendMessage")


def test_rate_limit_parsed():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"ok": False, "error_code": 429, "parameters": {"retry_after": 17}})

    bot = make_bot(handler)

    async def run():
        try:
            await bot.send_message(4242, "hi")
            return None
        except TelegramRateLimited as exc:
            return exc.retry_after
        finally:
            await bot.close()

    assert asyncio.run(run()) == 17.0


def test_control_only_admin(db, settings):
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/getMe"):
            return httpx.Response(200, json={"ok": True, "result": {"is_bot": True}})
        if request.url.path.endswith("/sendMessage"):
            sent.append(request)
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})
        return httpx.Response(200, json={"ok": True, "result": True})

    bot = make_bot(handler)
    control = TelegramControlBot(settings, db, bot)

    async def run():
        # Чужой пользователь: игнор.
        await control.handle_message(
            {"from": {"id": 9999}, "chat": {"id": 9999, "type": "private"}, "text": "/status"}
        )
        assert sent == []
        # Администратор: отвечает.
        await control.handle_message(
            {"from": {"id": 4242}, "chat": {"id": 4242, "type": "private"}, "text": "/status"}
        )
        assert len(sent) == 1
        # /pause и /resume меняют состояние.
        await control.handle_message(
            {"from": {"id": 4242}, "chat": {"id": 4242, "type": "private"}, "text": "/pause"}
        )
        assert db.paused is True
        await control.handle_message(
            {"from": {"id": 4242}, "chat": {"id": 4242, "type": "private"}, "text": "/resume"}
        )
        assert db.paused is False
        await bot.close()

    asyncio.run(run())
