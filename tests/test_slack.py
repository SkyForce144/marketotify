import asyncio
import json
import time
from dataclasses import replace

import httpx
import pytest

from conftest import make_event
from marketotify.app import Application, EventManager
from marketotify.db import Database
from marketotify.security import sanitize
from marketotify.slack_client import SlackWebhook, SlackError, valid_slack_webhook
from marketotify.slack_format import slack_payload_for_event
from marketotify.telegram_client import TelegramBot

URL = "https://hooks.slack.com/services/TTEST/BTEST/MOCK_WEBHOOK"

@pytest.mark.parametrize("url", ["http://hooks.slack.com/services/T/B/C", "https://hooks.slack.com.evil.test/services/T/B/C",
                                "https://hooks.slack.com@evil.test/services/T/B/C", URL + "?token=x", "https://hooks.slack.com/services/T/B"])
def test_reject_invalid_webhook(url):
    assert not valid_slack_webhook(url)
    with pytest.raises(ValueError):
        SlackWebhook(url)

def test_slack_settings_and_redaction(settings):
    enabled = replace(settings, slack_enabled=True, slack_webhook_url=URL)
    assert not enabled.validate()
    assert URL not in enabled.summary()
    assert URL not in sanitize(URL)
    assert any("SLACK" in err for err in replace(enabled, slack_webhook_url="bad").validate())

def test_slack_payload_private_default():
    ev = make_event(order_id="test-order", item_name="Game", text="Buyer secret; <!channel>")
    payload = slack_payload_for_event(ev, 5)
    assert "NEW_MESSAGE" in payload["text"] and "test-order" in payload["text"]
    assert "не подтверждён" in payload["text"]
    assert ev.text not in payload["text"] and ev.sender_name not in payload["text"]
    assert payload["mrkdwn"] is False and payload["unfurl_links"] is False
    assert ev.chat_url in payload["text"]

def test_slack_payload_sanitizes_optional_text_and_link():
    ev = make_event(text=URL + " plk_test_token", chat_url="https://evil.example/chat/")
    payload = slack_payload_for_event(ev, 5, include_text=True)
    assert URL not in payload["text"] and "plk_test_token" not in payload["text"]
    assert "evil.example" not in payload["text"]

def test_slack_atomic_and_dedup(db, settings):
    manager = EventManager(replace(settings, slack_enabled=True, slack_webhook_url=URL), db)
    e = make_event(timestamp=time.time())
    assert manager.accept(e)
    assert not manager.accept(e)
    assert db.stats()["outbox_queued"] == db.stats()["slack_queued"] == 1
    # Telegram and Slack delivery are independent.
    telegram = db.claim_due()[0]
    db.mark_sent(telegram["id"], 1, e.event_key)
    slack = db.claim_slack_due()
    assert slack and slack["event_key"] == e.event_key
    db.finish_slack(e.event_key, "sent")
    assert db.stats()["slack_sent"] == db.stats()["outbox_sent"] == 1

def test_slack_disabled_and_system_not_in_queue(db, settings):
    assert EventManager(settings, db).accept(make_event(timestamp=time.time()))
    enabled = EventManager(replace(settings, slack_enabled=True, slack_webhook_url=URL), db)
    assert not enabled.accept(make_event(message_id="system", is_system=True, timestamp=time.time()))
    assert not enabled.accept(make_event(message_id="baseline", timestamp=time.time()), baseline=True)
    assert db.stats()["slack_queued"] == 0

def test_slack_pause_and_unknown_restart(tmp_path, settings):
    path = str(tmp_path / "notify.db")
    d = Database(path)
    manager = EventManager(replace(settings, slack_enabled=True, slack_webhook_url=URL), d)
    e = make_event(timestamp=time.time())
    assert manager.accept(e)
    d.set_paused(True)
    assert d.claim_slack_due() is None
    d.set_paused(False)
    assert d.claim_slack_due()
    d.close()
    d = Database(path)
    try:
        d.recover_slack_inflight()
        assert d.stats()["slack_unknown"] == 1
        assert d.claim_slack_due() is None
        assert d.stats()["outbox_queued"] == 1
    finally:
        d.close()

def test_slack_send_ok():
    async def check():
        def handler(request):
            assert str(request.url) == URL
            assert json.loads(request.content)["text"] == "test"
            return httpx.Response(200, text="ok")
        c = SlackWebhook(URL, transport=httpx.MockTransport(handler))
        try:
            await c.send({"text":"test"})
        finally:
            await c.close()
    asyncio.run(check())

@pytest.mark.parametrize("status,unknown,permanent,retry", [(400,False,True,None),(403,False,True,None),
                                                          (429,False,False,17),(500,True,False,None)])
def test_slack_error_classification(status, unknown, permanent, retry):
    async def check():
        c = SlackWebhook(URL, transport=httpx.MockTransport(lambda r: httpx.Response(status, text="error",
                         headers={"Retry-After":"17"})))
        try:
            with pytest.raises(SlackError) as exc:
                await c.send({"text":"test"})
            assert (exc.value.unknown, exc.value.permanent, exc.value.retry_after) == (unknown,permanent,retry)
            assert URL not in str(exc.value)
        finally:
            await c.close()
    asyncio.run(check())

def test_slack_timeout_unknown_no_retry(db, settings):
    async def check():
        def handler(request):
            raise httpx.ReadTimeout("secret " + URL, request=request)
        c = SlackWebhook(URL, transport=httpx.MockTransport(handler))
        bot = TelegramBot(settings.telegram_bot_token, transport=httpx.MockTransport(lambda r: httpx.Response(200,json={"ok":True,"result":{"message_id":1}})))
        app = Application(replace(settings, slack_enabled=True, slack_webhook_url=URL), db, bot, slack=c)
        try:
            assert app.events.accept(make_event(timestamp=time.time()))
            assert await app._drain_slack_once() == 0
            assert db.stats()["slack_unknown"] == 1
            assert await app._drain_slack_once() == 0
            assert await app._drain_once() == 1
        finally:
            await app.close_slack()
            await bot.close()
    asyncio.run(check())

def test_global_rate_limit(db, settings):
    async def check():
        c = SlackWebhook(URL, transport=httpx.MockTransport(lambda r: httpx.Response(429,headers={"Retry-After":"20"})))
        bot = TelegramBot(settings.telegram_bot_token)
        app = Application(replace(settings, slack_enabled=True, slack_webhook_url=URL), db, bot, slack=c)
        try:
            for i in range(2):
                assert app.events.accept(make_event(message_id=str(i), timestamp=time.time()))
            assert await app._drain_slack_once() == 0
            assert db.stats()["slack_queued"] == 2
            assert db.claim_slack_due() is None
        finally:
            await app.close_slack()
            await bot.close()
    asyncio.run(check())

def test_no_extra_query_secrets_in_link():
    ev = make_event(chat_url="https://funpay.com/chat/?node=555&secret=bad")
    assert "secret=bad" not in slack_payload_for_event(ev, 5)["text"]
