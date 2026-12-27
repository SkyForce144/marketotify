import asyncio
import json
from urllib.parse import parse_qs

import httpx

from marketotify.app import EventManager
from marketotify.connectors.funpay import FunPayConnector, parse_bookmarks, parse_history_messages

BOOKMARKS_HTML = """
<div>
  <a class="contact-item unread" data-id="555">
    <div class="media-user-name">Buyer123</div>
    <div class="contact-item-message">Здравствуйте, товар ещё в наличии?</div>
    <div class="contact-item-time">15:32</div>
  </a>
  <a class="contact-item" data-id="777">
    <div class="media-user-name">Other</div>
    <div class="contact-item-message">Спасибо</div>
    <div class="contact-item-time">14:01</div>
  </a>
</div>
"""

HOME_HTML = """
<html><body data-app-data='{"userId": 111, "csrf-token": "csrf123"}'>
<div class="user-link-name">SellerMe</div>
</body></html>
"""


def msg(mid, author, name, text, image=None):
    img = f'<a class="chat-img-link" href="{image}"></a>' if image else ""
    return {
        "id": mid,
        "author": author,
        "html": (
            f'<div class="media-user-name"><a>{name}</a></div>'
            f'<div class="message-text">{text}</div>{img}'
        ),
    }


def test_parse_bookmarks():
    chats = parse_bookmarks(BOOKMARKS_HTML)
    assert [c.chat_id for c in chats] == [555, 777]
    assert chats[0].name == "Buyer123"
    assert chats[0].unread is True
    assert chats[0].last_time == "15:32"


def test_parse_history_messages():
    parsed = parse_history_messages(
        [
            msg(1002, 111, "SellerMe", "Ответ продавца"),
            msg(1001, 222, "Buyer123", "Привет", image="https://funpay.com/files/1.jpg"),
        ],
        555,
    )
    assert [m["id"] for m in parsed] == ["1001", "1002"]  # сортировка по id
    assert parsed[0]["image"] == "https://funpay.com/files/1.jpg"
    assert parsed[0]["author_name"] == "Buyer123"


def make_transport(state):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(
                200,
                text=HOME_HTML,
                headers={"set-cookie": "PHPSESSID=abc123; path=/"},
            )
        if request.url.path == "/runner/":
            form = parse_qs(request.content.decode())
            objects = json.loads(form["objects"][0])
            types = [o["type"] for o in objects]
            out = []
            if "chat_bookmarks" in types:
                out.append(
                    {
                        "type": "chat_bookmarks",
                        "id": 111,
                        "tag": "tag-bm-1",
                        "data": {"html": state["bookmarks"]},
                    }
                )
            if "orders_counters" in types:
                out.append({"type": "orders_counters", "id": 111, "tag": "tag-o1", "data": {"html": ""}})
            for o in objects:
                if o["type"] == "chat_node":
                    cid = o["id"]
                    out.append(
                        {
                            "type": "chat_node",
                            "id": cid,
                            "tag": "ctag",
                            "data": {"messages": state["histories"].get(cid, [])},
                        }
                    )
            return httpx.Response(200, json={"objects": out})
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def test_connector_baseline_then_new_message(db, settings):
    state = {
        "bookmarks": BOOKMARKS_HTML,
        "histories": {
            555: [
                msg(1001, 222, "Buyer123", "Здравствуйте, товар ещё в наличии?"),
                msg(1002, 111, "SellerMe", "Да, в наличии"),
            ],
            777: [msg(2001, 333, "Other", "Спасибо")],
        },
    }
    transport = make_transport(state)
    connector = FunPayConnector(
        db, EventManager(settings, db),
        golden_key=settings.funpay_golden_key,
        transport=transport,
    )

    async def run():
        # Первый опрос: baseline, уведомлений нет.
        assert await connector.poll_once() == 0
        assert db.stats()["outbox_queued"] == 0
        # Новое входящее сообщение в том же чате.
        state["histories"][555] = [
            msg(1001, 222, "Buyer123", "Здравствуйте, товар ещё в наличии?"),
            msg(1002, 111, "SellerMe", "Да, в наличии"),
            msg(1003, 222, "Buyer123", "Отлично, беру"),
        ]
        state["bookmarks"] = BOOKMARKS_HTML.replace("Здравствуйте, товар ещё в наличии?", "Отлично, беру").replace("15:32", "15:40")
        assert await connector.poll_once() == 1
        # Повторный опрос без изменений: дублей нет.
        assert await connector.poll_once() == 0
        await connector.close()

    asyncio.run(run())
    assert db.stats()["outbox_queued"] == 1
    claimed = db.claim_due(limit=5)
    payload_text = claimed[0]["payload"]["text"]
    assert "Отлично, беру" in payload_text
    assert "Buyer123" in payload_text
    assert claimed[0]["payload"]["url"] == "https://funpay.com/chat/?node=555"


def test_connector_auth_error(db, settings):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="forbidden")

    connector = FunPayConnector(
        db, EventManager(settings, db),
        golden_key="bad", transport=httpx.MockTransport(handler),
    )

    async def run():
        try:
            await connector.poll_once()
            raise AssertionError("ожидалась AuthError")
        except Exception as exc:
            assert exc.__class__.__name__ == "AuthError"
        finally:
            await connector.close()

    asyncio.run(run())
