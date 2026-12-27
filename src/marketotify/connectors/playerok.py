from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any

import httpx

from ..db import Database
from ..models import AuthError, ConnectorError, IncomingMessage, RateLimitError
from ..security import sanitize
from .base import BaseConnector, EventSink

logger = logging.getLogger("marketotify.playerok")

GRAPHQL_URL = "https://public-api.playerok.com/v2/graphql"

VIEWER_QUERY = """
query Viewer { viewer { id username unreadChatsCounter } }
"""

CHATS_QUERIES = [
    # Вариант 1: полный (lastMessage + deal/item)
    """
    query Chats($pagination: Pagination, $filter: ChatFilter) {
      chats(pagination: $pagination, filter: $filter) {
        edges { node {
          id type status unreadMessagesCounter
          participants { id username }
          lastMessage {
            id text createdAt event
            user { id username }
            images { id url }
            file { url }
            deal { id item { id name } }
            item { id name }
          }
          deals { id item { id name } }
        } }
        pageInfo { hasNextPage endCursor }
        totalCount
      }
    }
    """,
    # Вариант 2: без deal/item/вложений
    """
    query Chats($pagination: Pagination, $filter: ChatFilter) {
      chats(pagination: $pagination, filter: $filter) {
        edges { node {
          id type status unreadMessagesCounter
          participants { id username }
          lastMessage { id text createdAt event user { id username } }
        } }
        pageInfo { hasNextPage endCursor }
        totalCount
      }
    }
    """,
    # Вариант 3: минимальный (только unread-счётчики; кандидаты — непрочитанные чаты)
    """
    query Chats($pagination: Pagination, $filter: ChatFilter) {
      chats(pagination: $pagination, filter: $filter) {
        edges { node {
          id unreadMessagesCounter
          participants { id username }
        } }
        pageInfo { hasNextPage endCursor }
        totalCount
      }
    }
    """,
]

MESSAGES_QUERIES = [
    """
    query ChatMessages($pagination: Pagination, $filter: ChatMessageFilter) {
      chatMessages(pagination: $pagination, filter: $filter) {
        edges { node {
          id text createdAt event isRead
          user { id username }
          images { id url }
          file { url }
          deal { id item { id name } }
          item { id name }
        } }
        pageInfo { hasNextPage endCursor }
        totalCount
      }
    }
    """,
    """
    query ChatMessages($pagination: Pagination, $filter: ChatMessageFilter) {
      chatMessages(pagination: $pagination, filter: $filter) {
        edges { node { id text createdAt event user { id username } } }
        pageInfo { hasNextPage endCursor }
        totalCount
      }
    }
    """,
]


def parse_iso(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _edges_to_nodes(connection: dict | None) -> list[dict]:
    if not isinstance(connection, dict):
        return []
    nodes: list[dict] = []
    for edge in connection.get("edges") or []:
        if isinstance(edge, dict) and isinstance(edge.get("node"), dict):
            nodes.append(edge["node"])
    return nodes


def _attachments(msg: dict) -> tuple[str, ...]:
    out: list[str] = []
    for img in msg.get("images") or []:
        if isinstance(img, dict) and img.get("url"):
            out.append(str(img["url"]))
    file_obj = msg.get("file")
    if isinstance(file_obj, dict) and file_obj.get("url"):
        out.append(str(file_obj["url"]))
    return tuple(out)


def _item_name(msg: dict) -> str | None:
    deal = msg.get("deal") if isinstance(msg.get("deal"), dict) else {}
    item = deal.get("item") if isinstance(deal.get("item"), dict) else {}
    if item.get("name"):
        return str(item["name"])
    top = msg.get("item") if isinstance(msg.get("item"), dict) else {}
    return str(top["name"]) if top.get("name") else None


def _order_id(msg: dict) -> str | None:
    deal = msg.get("deal") if isinstance(msg.get("deal"), dict) else {}
    return str(deal["id"]) if deal.get("id") else None


class PlayerOKConnector(BaseConnector):
    """PlayerOK: официальный GraphQL API v2 по Bearer API-ключу (plk_...).

    Только чтение: chats/chatMessages/viewer. Отправка сообщений не выполняется.
    Используется опрос списка чатов + истории изменившихся чатов с послойными
    fallback-запросами (если схема площадки изменится, минимальный запрос
    продолжит работать по непрочитанным чатам).
    """

    marketplace = "playerok"

    def __init__(
        self,
        db: Database,
        sink: EventSink,
        *,
        api_token: str,
        page_size: int = 24,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 20.0,
    ):
        super().__init__(db, sink)
        self._token = api_token
        self._page_size = max(1, min(page_size, 50))
        self._client = httpx.AsyncClient(
            timeout=timeout,
            transport=transport,
            headers={"authorization": f"Bearer {api_token}", "content-type": "application/json"},
        )
        self.account_id: str | None = None
        self.username: str = ""
        self._chats_variant = 0  # индекс рабочего варианта запроса chats

    async def close(self) -> None:
        await self._client.aclose()

    async def reset(self) -> None:
        self.account_id = None
        self._chats_variant = 0

    async def _graphql(self, operation: str, query: str, variables: dict) -> dict:
        try:
            resp = await self._client.post(
                GRAPHQL_URL,
                json={"operationName": operation, "query": query, "variables": variables},
            )
        except httpx.HTTPError as exc:
            raise ConnectorError(f"PlayerOK: сеть недоступна ({type(exc).__name__})") from exc
        if resp.status_code in (401, 403):
            raise AuthError(f"PlayerOK: авторизация недействительна (HTTP {resp.status_code})")
        if resp.status_code == 429:
            retry_after = resp.headers.get("retry-after")
            delay = float(retry_after) if retry_after and retry_after.replace('.', '', 1).isdigit() else None
            raise RateLimitError("PlayerOK: ограничение частоты запросов (HTTP 429)", delay)
        try:
            data = resp.json()
        except ValueError as exc:
            raise ConnectorError(f"PlayerOK: некорректный JSON (HTTP {resp.status_code})") from exc
        if isinstance(data, dict) and data.get("errors"):
            errors = data["errors"]
            text = sanitize(str(errors)[:300])
            if "unauth" in text.lower() or "401" in text or "403" in text:
                raise AuthError(f"PlayerOK: авторизация недействительна ({text})")
            raise ConnectorError(f"PlayerOK GraphQL {operation}: {text}")
        result = data.get("data") if isinstance(data, dict) else None
        if not isinstance(result, dict):
            raise ConnectorError(f"PlayerOK GraphQL {operation}: нет data")
        return result

    async def _viewer(self, force: bool = False) -> dict:
        if self.account_id and not force:
            return {"id": self.account_id, "username": self.username}
        data = await self._graphql("Viewer", VIEWER_QUERY, {})
        viewer = data.get("viewer") or {}
        if not viewer.get("id"):
            raise AuthError("PlayerOK: viewer не вернул идентификатор аккаунта")
        self.account_id = str(viewer["id"])
        self.username = str(viewer.get("username") or "")
        return viewer

    async def check_auth(self) -> str:
        viewer = await self._viewer(force=True)
        return str(viewer.get("username") or self.account_id or "")

    async def _fetch_chats(self) -> tuple[list[dict], int]:
        """Возвращает (узлы чатов, индекс сработавшего варианта запроса)."""
        last_error: Exception | None = None
        order = [self._chats_variant] + [i for i in range(len(CHATS_QUERIES)) if i != self._chats_variant]
        for idx in order:
            try:
                data = await self._graphql(
                    "Chats",
                    CHATS_QUERIES[idx],
                    {"pagination": {"first": self._page_size}, "filter": {"userId": self.account_id}},
                )
                self._chats_variant = idx
                return _edges_to_nodes(data.get("chats")), idx
            except AuthError:
                raise
            except (ConnectorError, RateLimitError) as exc:
                if isinstance(exc, RateLimitError):
                    raise
                last_error = exc
                continue
        raise ConnectorError(f"PlayerOK: все варианты запроса чатов не сработали ({sanitize(last_error)})")

    async def _fetch_messages(self, chat_id: str) -> list[dict]:
        last_error: Exception | None = None
        for query in MESSAGES_QUERIES:
            for pagination in ({"last": self._page_size}, {"first": self._page_size}):
                try:
                    data = await self._graphql(
                        "ChatMessages",
                        query,
                        {"pagination": pagination, "filter": {"chatId": chat_id}},
                    )
                    return _edges_to_nodes(data.get("chatMessages"))
                except AuthError:
                    raise
                except RateLimitError:
                    raise
                except ConnectorError as exc:
                    last_error = exc
                    continue
        raise ConnectorError(f"PlayerOK: не удалось получить сообщения чата ({sanitize(last_error)})")

    def _to_event(self, chat_id: str, counterpart: str, msg: dict, account_id: str) -> IncomingMessage | None:
        mid = msg.get("id")
        if not mid:
            return None
        user = msg.get("user") if isinstance(msg.get("user"), dict) else {}
        ts = parse_iso(msg.get("createdAt")) or time.time()
        text = str(msg.get("text") or "")
        is_system = bool(msg.get("event")) or text.startswith("{{")
        return IncomingMessage(
            marketplace=self.marketplace,
            account_id=account_id,
            chat_id=str(chat_id),
            message_id=str(mid),
            sender_id=str(user["id"]) if user.get("id") else None,
            sender_name=str(user.get("username") or counterpart or "—"),
            text=text,
            timestamp=ts,
            chat_url=f"https://playerok.com/chats/{chat_id}",
            item_name=_item_name(msg),
            order_id=_order_id(msg),
            attachments=_attachments(msg),
            is_system=is_system,
        )

    async def poll_once(self) -> int:
        await self._viewer()
        account_id = str(self.account_id)
        chats, variant = await self._fetch_chats()
        notified = 0

        for chat in chats:
            chat_id = str(chat.get("id") or "")
            if not chat_id:
                continue
            participants = chat.get("participants") or []
            counterpart = ""
            for p in participants:
                if isinstance(p, dict) and str(p.get("id")) != account_id and p.get("username"):
                    counterpart = str(p["username"])
                    break

            last_msg = chat.get("lastMessage") if isinstance(chat.get("lastMessage"), dict) else None
            unread = chat.get("unreadMessagesCounter") or 0
            cursor = self.db.get_cursor(self.marketplace, account_id, chat_id)
            baseline = cursor is None or not cursor.get("baseline_done")

            if variant == 2:
                candidate = bool(unread) or baseline
            else:
                last_id = str(last_msg["id"]) if last_msg and last_msg.get("id") else None
                candidate = baseline or (last_id is not None and last_id != (cursor or {}).get("last_message_id"))
            if not candidate:
                continue

            history = await self._fetch_messages(chat_id)
            by_id: dict[str, dict] = {}
            for m in history:
                if isinstance(m, dict) and m.get("id"):
                    by_id[str(m["id"])] = m
            if last_msg and last_msg.get("id"):
                by_id.setdefault(str(last_msg["id"]), last_msg)

            events: list[IncomingMessage] = []
            for m in by_id.values():
                ev = self._to_event(chat_id, counterpart, m, account_id)
                if ev:
                    events.append(ev)
            events.sort(key=lambda e: e.timestamp)

            if baseline:
                for ev in events:
                    self.db.mark_seen(ev)
                if events:
                    last = events[-1]
                    self.db.set_cursor(
                        self.marketplace, account_id, chat_id,
                        last_message_id=last.message_id, last_message_at=last.timestamp,
                        baseline_done=True,
                    )
                else:
                    self.db.set_cursor(
                        self.marketplace, account_id, chat_id, baseline_done=True,
                        last_message_at=time.time(),
                    )
                continue

            cursor_last_id = (cursor or {}).get("last_message_id")
            cursor_ts = (cursor or {}).get("last_message_at") or 0.0
            # Позиция курсора в истории; если не найден — фильтр по времени с запасом 2 сек.
            start_idx = 0
            found = False
            for i, ev in enumerate(events):
                if ev.message_id == cursor_last_id:
                    start_idx = i + 1
                    found = True
                    break
            for idx, ev in enumerate(events):
                if found:
                    if idx < start_idx:
                        continue
                elif ev.timestamp < cursor_ts - 2:
                    continue
                if ev.is_own(account_id) or ev.is_system:
                    self.db.mark_seen(ev)
                elif not (ev.text or ev.attachments):
                    self.db.mark_seen(ev)
                else:
                    if self.sink.accept(ev):
                        notified += 1

            if events:
                last = events[-1]
                self.db.set_cursor(
                    self.marketplace, account_id, chat_id,
                    last_message_id=last.message_id, last_message_at=max(last.timestamp, cursor_ts or 0),
                    baseline_done=True,
                )
        return notified
