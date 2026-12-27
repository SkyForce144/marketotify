from __future__ import annotations

import json
import logging
import random
import re
import string
import time
from dataclasses import dataclass

import httpx
from bs4 import BeautifulSoup

from ..db import Database
from ..models import AuthError, ConnectorError, IncomingMessage, RateLimitError
from ..security import sanitize
from .base import BaseConnector, EventSink

logger = logging.getLogger("marketotify.funpay")

BASE_URL = "https://funpay.com"
BOT_CHARACTER = "⁤"  # невидимый символ ботов Cardinal — такие сообщения не свои как покупатель


def random_tag() -> str:
    """Тег runner: 10 случайных символов (цифры+латиница), как ждёт FunPay."""
    return "".join(random.choice(string.digits + string.ascii_lowercase) for _ in range(10))


@dataclass(frozen=True)
class ChatShortcut:
    chat_id: int
    name: str
    last_text: str
    last_time: str
    unread: bool


def parse_bookmarks(html_text: str) -> list[ChatShortcut]:
    """Парсит HTML списка чатов из runner chat_bookmarks (контракт изучен по FunPayAPI)."""
    soup = BeautifulSoup(html_text or "", "html.parser")
    result: list[ChatShortcut] = []
    for a in soup.find_all("a", class_="contact-item"):
        raw_id = a.get("data-id")
        if raw_id is None:
            continue
        try:
            chat_id = int(raw_id)
        except ValueError:
            continue
        msg_el = a.find("div", class_="contact-item-message")
        if msg_el is None:
            continue  # удалённый админами чат
        name_el = a.find("div", class_="media-user-name")
        time_el = a.find("div", class_="contact-item-time")
        result.append(
            ChatShortcut(
                chat_id=chat_id,
                name=name_el.get_text(strip=True) if name_el else "",
                last_text=msg_el.get_text(strip=True),
                last_time=time_el.get_text(strip=True) if time_el else "",
                unread="unread" in (a.get("class") or []),
            )
        )
    return result


def parse_history_messages(messages: list[dict], chat_id: int | str) -> list[dict]:
    """Нормализует сообщения runner chat_node payload в плоские dict."""
    out: list[dict] = []
    for m in messages or []:
        if not isinstance(m, dict) or "id" not in m:
            continue
        html_text = m.get("html") or ""
        soup = BeautifulSoup(html_text, "html.parser")
        author_name = ""
        name_el = soup.find("div", class_="media-user-name")
        if name_el:
            link = name_el.find("a")
            author_name = (link.get_text(strip=True) if link else name_el.get_text(strip=True))
        image_link = None
        img = soup.find("a", class_="chat-img-link")
        if img:
            image_link = img.get("href")
        text_el = soup.find("div", class_="message-text")
        alert_el = soup.find("div", class_="alert")
        if text_el:
            text = text_el.get_text("\n", strip=True)
        elif alert_el:
            text = alert_el.get_text(" ", strip=True)
        else:
            text = ""
        if text.startswith(BOT_CHARACTER):
            text = text[len(BOT_CHARACTER):]
        out.append(
            {
                "id": str(m["id"]),
                "author_id": str(m.get("author", "")),
                "author_name": author_name,
                "text": text,
                "image": image_link,
            }
        )
    out.sort(key=lambda x: int(x["id"]) if x["id"].isdigit() else 0)
    return out


class FunPayConnector(BaseConnector):
    """FunPay: cookie golden_key + POST /runner/ (chat_bookmarks, chat_node).

    Реализация написана самостоятельно по изученному протоколу веб-интерфейса
    FunPay (методы runner, формат bookmarks/history). Чужие библиотеки не копируются.
    Только чтение: отправка сообщений/изменение аккаунта не выполняются.
    """

    marketplace = "funpay"

    def __init__(
        self,
        db: Database,
        sink: EventSink,
        *,
        golden_key: str,
        user_agent: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 20.0,
    ):
        super().__init__(db, sink)
        self._golden_key = golden_key
        self._user_agent = user_agent or "Mozilla/5.0"
        self._client = httpx.AsyncClient(timeout=timeout, transport=transport, follow_redirects=True)
        # ВАЖНО: golden_key кладём в cookie-jar httpx, а не в заголовок Cookie.
        # Иначе после первого ответа jar (PHPSESSID/golden_seal) вытесняет
        # ручной заголовок, и FunPay перестаёт видеть авторизацию (HTTP 400).
        if golden_key:
            self._client.cookies.set("golden_key", golden_key, domain="funpay.com", path="/")
        self.account_id: str | None = None
        self.username: str = ""
        self._csrf: str | None = None
        self._phpsessid: str | None = None
        self._initiated_at: float = 0.0
        self._bookmark_tag: str = random_tag()
        self._orders_tag: str = random_tag()

    async def close(self) -> None:
        await self._client.aclose()

    async def reset(self) -> None:
        self.account_id = None
        self._csrf = None
        self._bookmark_tag = random_tag()
        self._orders_tag = random_tag()

    def _headers(self, extra: dict | None = None) -> dict:
        # Cookie НЕ задаём вручную: их собирает jar httpx (golden_key + PHPSESSID + golden_seal).
        headers = {
            "user-agent": self._user_agent,
            "accept": "*/*",
        }
        if extra:
            headers.update(extra)
        return headers

    def _handle_status(self, resp: httpx.Response) -> None:
        if resp.status_code == 403:
            raise AuthError("FunPay: авторизация недействительна (HTTP 403, golden_key)")
        if resp.status_code == 429:
            retry_after = resp.headers.get("retry-after")
            delay = float(retry_after) if retry_after and retry_after.isdigit() else None
            raise RateLimitError("FunPay: ограничение частоты запросов (HTTP 429)", delay)
        if resp.status_code != 200:
            raise ConnectorError(f"FunPay: HTTP {resp.status_code}")

    async def ensure_account(self, force: bool = False) -> None:
        if self.account_id and self._csrf and not force:
            if time.time() - self._initiated_at < 45 * 60:
                return
        resp = await self._client.get(f"{BASE_URL}/", headers=self._headers())
        self._handle_status(resp)
        html_text = resp.text
        if "user-link-name" not in html_text or "data-app-data" not in html_text:
            raise AuthError("FunPay: не удалось подтвердить авторизацию (нет данных аккаунта)")
        soup = BeautifulSoup(html_text, "html.parser")
        body = soup.find("body")
        raw_app = body.get("data-app-data") if body else None
        if not raw_app:
            raise AuthError("FunPay: отсутствует data-app-data")
        try:
            app_data = json.loads(raw_app)
            self.account_id = str(app_data["userId"])
            self._csrf = str(app_data["csrf-token"])
        except (ValueError, KeyError, TypeError) as exc:
            raise AuthError("FunPay: некорректные данные аккаунта") from exc
        name_el = soup.find("div", class_="user-link-name")
        self.username = name_el.get_text(strip=True) if name_el else ""
        phpsessid = resp.cookies.get("PHPSESSID")
        if phpsessid:
            self._phpsessid = phpsessid
            self._client.cookies.set("PHPSESSID", phpsessid, domain="funpay.com", path="/")
        self._initiated_at = time.time()

    async def check_auth(self) -> str:
        await self.ensure_account(force=True)
        return self.username or str(self.account_id)

    async def _runner(self, objects: list[dict]) -> list[dict]:
        await self.ensure_account()
        headers = self._headers(
            {
                "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
                "x-requested-with": "XMLHttpRequest",
            }
        )
        payload = {
            "objects": json.dumps(objects),
            "request": "False",
            "csrf_token": self._csrf or "",
        }
        resp = await self._client.post(f"{BASE_URL}/runner/", headers=headers, data=payload)
        self._handle_status(resp)
        try:
            data = resp.json()
        except ValueError as exc:
            raise ConnectorError("FunPay: некорректный JSON runner") from exc
        objects_out = data.get("objects") if isinstance(data, dict) else None
        if not isinstance(objects_out, list):
            raise ConnectorError("FunPay: нет objects в ответе runner")
        return objects_out

    async def _fetch_bookmarks(self) -> list[ChatShortcut]:
        assert self.account_id
        objects = [
            {"type": "chat_bookmarks", "id": int(self.account_id), "tag": self._bookmark_tag, "data": False},
            {"type": "orders_counters", "id": int(self.account_id), "tag": self._orders_tag, "data": False},
        ]
        out = await self._runner(objects)
        shortcuts: list[ChatShortcut] = []
        for obj in out:
            if not isinstance(obj, dict):
                continue
            if obj.get("type") == "chat_bookmarks":
                if obj.get("tag"):
                    self._bookmark_tag = str(obj["tag"])
                data = obj.get("data")
                if not data:
                    raise AuthError("FunPay: runner вернул пустые данные чатов (сессия недействительна)")
                shortcuts = parse_bookmarks((data or {}).get("html") or "")
            elif obj.get("type") == "orders_counters" and obj.get("tag"):
                self._orders_tag = str(obj["tag"])
        return shortcuts

    async def _fetch_histories(self, chat_ids: list[int]) -> dict[int, list[dict]]:
        result: dict[int, list[dict]] = {}
        for start in range(0, len(chat_ids), 10):
            pack = chat_ids[start : start + 10]
            objects = [
                {
                    "type": "chat_node",
                    "id": cid,
                    "tag": "00000000",
                    "data": {"node": cid, "last_message": -1, "content": ""},
                }
                for cid in pack
            ]
            out = await self._runner(objects)
            for obj in out:
                if not isinstance(obj, dict) or obj.get("type") != "chat_node":
                    continue
                cid = obj.get("id")
                data = obj.get("data") or {}
                msgs = data.get("messages") if isinstance(data, dict) else []
                result[int(cid)] = parse_history_messages(msgs or [], cid)
        return result

    async def poll_once(self) -> int:
        if not self.account_id:
            await self.ensure_account(force=True)
        account_id = str(self.account_id)
        shortcuts = await self._fetch_bookmarks()

        candidates: list[ChatShortcut] = []
        for sc in shortcuts:
            cursor = self.db.get_cursor(self.marketplace, account_id, str(sc.chat_id))
            if cursor is None:
                candidates.append(sc)
            elif not cursor.get("baseline_done"):
                candidates.append(sc)
            elif sc.unread or sc.last_text != (cursor.get("shortcut_text") or "") or sc.last_time != (cursor.get("shortcut_time") or ""):
                candidates.append(sc)
            else:
                # Обновим shortcut без изменения last_message_id.
                self.db.set_cursor(
                    self.marketplace, account_id, str(sc.chat_id),
                    shortcut_text=sc.last_text, shortcut_time=sc.last_time,
                )

        if not candidates:
            return 0

        histories = await self._fetch_histories([c.chat_id for c in candidates])
        notified = 0
        now_ts = time.time()
        for sc in candidates:
            messages = histories.get(sc.chat_id, [])
            cursor = self.db.get_cursor(self.marketplace, account_id, str(sc.chat_id))
            baseline = cursor is None or not cursor.get("baseline_done")
            last_id_int = 0
            if cursor and cursor.get("last_message_id") and str(cursor["last_message_id"]).isdigit():
                last_id_int = int(cursor["last_message_id"])

            for m in messages:
                mid_int = int(m["id"]) if m["id"].isdigit() else 0
                last_id_int = max(last_id_int, mid_int)
                event = IncomingMessage(
                    marketplace=self.marketplace,
                    account_id=account_id,
                    chat_id=str(sc.chat_id),
                    message_id=m["id"],
                    sender_id=m["author_id"] or None,
                    sender_name=m["author_name"] or sc.name,
                    text=m["text"] or "",
                    timestamp=now_ts,
                    chat_url=f"https://funpay.com/chat/?node={sc.chat_id}",
                    attachments=(m["image"],) if m.get("image") else (),
                    is_system=(m["author_id"] == "0"),
                )
                if baseline:
                    self.db.mark_seen(event)
                elif mid_int <= (int(cursor["last_message_id"]) if cursor and str(cursor.get("last_message_id") or "").isdigit() else 0):
                    continue
                elif event.is_own(account_id) or event.is_system:
                    self.db.mark_seen(event)
                elif not (event.text or event.attachments):
                    self.db.mark_seen(event)
                else:
                    if self.sink.accept(event):
                        notified += 1

            self.db.set_cursor(
                self.marketplace,
                account_id,
                str(sc.chat_id),
                last_message_id=str(last_id_int) if last_id_int else None,
                last_message_at=now_ts,
                shortcut_text=sc.last_text,
                shortcut_time=sc.last_time,
                baseline_done=True,
            )
        return notified
