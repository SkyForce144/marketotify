import asyncio
import json

import httpx

from marketotify.app import EventManager
from marketotify.connectors.playerok import PlayerOKConnector, parse_iso

TS1 = "2026-12-27T10:32:10Z"
TS2 = "2026-12-27T10:33:25Z"
TS3 = "2026-12-27T10:34:00Z"


def pmsg(mid, ts, user_id, username, text, deal=None, event=None):
    return {
        "id": mid,
        "text": text,
        "createdAt": ts,
        "event": event,
        "user": {"id": user_id, "username": username},
        "images": [],
        "deal": deal,
    }


def make_transport(state):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode() or "{}")
        op = body.get("operationName")
        if op == "Viewer":
            return httpx.Response(200, json={"data": {"viewer": {"id": "me1", "username": "Me", "unreadChatsCounter": 1}}})
        if op == "Chats":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "chats": {
                            "edges": [{"node": state["chat_node"]}],
                            "pageInfo": {"hasNextPage": False, "endCursor": None},
                            "totalCount": 1,
                        }
                    }
                },
            )
        if op == "ChatMessages":
            edges = [{"node": m} for m in state["messages"]]
            return httpx.Response(
                200,
                json={"data": {"chatMessages": {"edges": edges, "pageInfo": {"hasNextPage": False, "endCursor": None}, "totalCount": len(edges)}}},
            )
        return httpx.Response(404, json={"errors": [{"message": "unknown op"}]})

    return httpx.MockTransport(handler)


def test_parse_iso():
    assert parse_iso(TS1) is not None
    assert parse_iso("bad") is None
    assert parse_iso(None) is None


def base_state():
    deal = {"id": "deal9", "item": {"id": "i1", "name": "Game X"}}
    m1 = pmsg("m1", TS1, "u2", "Player123", "Когда сможете доставить товар?", deal=deal)
    return {
        "messages": [m1],
        "chat_node": {
            "id": "chat-uuid-1",
            "unreadMessagesCounter": 1,
            "participants": [
                {"id": "me1", "username": "Me"},
                {"id": "u2", "username": "Player123"},
            ],
            "lastMessage": m1,
        },
    }


def test_connector_baseline_then_new_and_system(db, settings):
    state = base_state()
    connector = PlayerOKConnector(
        db, EventManager(settings, db),
        api_token=settings.playerok_api_token,
        transport=make_transport(state),
    )

    async def run():
        assert await connector.poll_once() == 0  # baseline
        assert db.stats()["outbox_queued"] == 0

        m2 = pmsg("m2", TS2, "u2", "Player123", "Напишите, когда будет готово", deal={"id": "deal9", "item": {"id": "i1", "name": "Game X"}})
        state["messages"] = state["messages"] + [m2]
        state["chat_node"]["lastMessage"] = m2
        assert await connector.poll_once() == 1

        # Системное событие не должно уведомлять как сообщение покупателя.
        m3 = pmsg("m3", TS3, "u2", "Player123", "{{ITEM_PAID}}", event="ITEM_PAID")
        state["messages"] = state["messages"] + [m3]
        state["chat_node"]["lastMessage"] = m3
        assert await connector.poll_once() == 0

        # Без изменений дублей нет.
        assert await connector.poll_once() == 0
        await connector.close()

    asyncio.run(run())
    assert db.stats()["outbox_queued"] == 1
    claimed = db.claim_due(limit=5)
    payload = claimed[0]["payload"]
    assert "PLAYEROK — НОВОЕ СООБЩЕНИЕ" in payload["text"]
    assert "Player123" in payload["text"]
    assert "Напишите, когда будет готово" in payload["text"]
    assert "Game X" in payload["text"]
    assert payload["url"] == "https://playerok.com/chats/chat-uuid-1"


def test_connector_auth_error(db, settings):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"errors": [{"message": "unauthenticated"}]})

    connector = PlayerOKConnector(
        db, EventManager(settings, db),
        api_token="bad", transport=httpx.MockTransport(handler),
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
