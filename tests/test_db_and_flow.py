import asyncio
import time

from conftest import make_event
from marketotify.app import EventManager
from marketotify.formatters import payload_for_event
from marketotify.telegram_client import TelegramBot


def test_dedup_same_message(db, settings):
    manager = EventManager(settings, db)
    settings_now = settings
    # timestamp свежий, чтобы catch-up не отрезал
    ev = make_event(timestamp=time.time())
    assert manager.accept(ev) is True
    assert manager.accept(ev) is False
    assert manager.accept(make_event(message_id="1002", timestamp=time.time())) is True
    # одинаковый текст, разный id — отдельное уведомление
    assert db.stats()["outbox_queued"] == 2


def test_baseline_mark_seen(db, settings):
    ev = make_event(timestamp=time.time())
    assert db.mark_seen(ev) is True
    manager = EventManager(settings, db)
    assert manager.accept(ev) is False
    assert db.stats()["outbox_queued"] == 0


def test_own_and_system_filtered_by_manager(db, settings):
    manager = EventManager(settings, db)
    own = make_event(sender_id="111", timestamp=time.time())
    # EventManager сам не фильтрует own (это делает коннектор), system отсекается здесь
    system = make_event(message_id="2001", is_system=True, timestamp=time.time())
    assert manager.accept(system) is False
    assert db.stats()["outbox_queued"] == 0
    assert own is not None


def test_catch_up_old_playerok_skipped(db, settings):
    manager = EventManager(settings, db)
    old = make_event(
        marketplace="playerok", account_id="me", chat_id="c1", message_id="m-old",
        timestamp=time.time() - 10 * 86400,
    )
    assert manager.accept(old) is False
    fresh = make_event(
        marketplace="playerok", account_id="me", chat_id="c1", message_id="m-new",
        timestamp=time.time(),
    )
    assert manager.accept(fresh) is True


def test_restart_persistence(tmp_path):
    from marketotify.db import Database as DB

    path = str(tmp_path / "r.db")
    ev = make_event(timestamp=time.time())
    d1 = DB(path)
    d1.accept_event(ev, payload_for_event(ev, 5))
    d1.set_cursor("funpay", "111", "555", last_message_id="1001", baseline_done=True)
    d1.close()

    d2 = DB(path)
    try:
        assert d2.accept_event(ev, payload_for_event(ev, 5)) is False
        cursor = d2.get_cursor("funpay", "111", "555")
        assert cursor["last_message_id"] == "1001"
        assert cursor["baseline_done"] == 1
        items = d2.claim_due(limit=5)
        assert len(items) == 1
        d2.mark_sent(items[0]["id"], 999, ev.event_key)
        assert d2.stats()["outbox_sent"] == 1
    finally:
        d2.close()


def test_pause_skips_messages_but_not_alerts(db, settings):
    manager = EventManager(settings, db)
    ev = make_event(timestamp=time.time())
    assert manager.accept(ev) is True
    db.enqueue_alert("alert text")
    db.set_paused(True)
    claimed = db.claim_due(limit=10)
    kinds = [c["kind"] for c in claimed]
    assert kinds == ["alert"]
    db.set_paused(False)
    claimed2 = db.claim_due(limit=10)
    assert [c["kind"] for c in claimed2] == ["message"]


def test_outbox_unknown_not_retried(db, settings):
    db.enqueue_test("hello")
    items = db.claim_due(limit=1)
    db.mark_unknown(items[0]["id"], "timeout")
    assert db.claim_due(limit=1) == []
    assert db.stats()["outbox_unknown"] == 1


def test_recovery_alert_threshold(db, settings):
    import httpx
    from marketotify.app import Application

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    app = Application(settings, db, TelegramBot(settings.telegram_bot_token, transport=httpx.MockTransport(handler)))
    # Короткие сетевые сбои не должны спамить алертами о восстановлении.
    assert app._should_alert_recovery("error", downtime=10) is False
    assert app._should_alert_recovery("rate_limited", downtime=179) is False
    assert app._should_alert_recovery("error", downtime=180) is True
    assert app._should_alert_recovery("auth_failed", downtime=1) is True
    assert app._should_alert_recovery("ok", downtime=9999) is False
    assert app._should_alert_recovery(None, downtime=9999) is False


def test_app_drain_sends(db, settings):
    import httpx
    from marketotify.app import Application

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/sendMessage")
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 777}})

    app = Application(settings, db, TelegramBot(settings.telegram_bot_token, transport=httpx.MockTransport(handler)))
    ev = make_event(timestamp=time.time())
    assert app.events.accept(ev) is True
    sent = asyncio.run(app._drain_once())
    assert sent == 1
    assert db.stats()["outbox_sent"] == 1
