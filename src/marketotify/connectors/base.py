from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Protocol

from ..db import Database
from ..models import IncomingMessage


class EventSink(Protocol):
    def accept(self, event: IncomingMessage, *, baseline: bool = False) -> bool:
        """Принять событие: baseline=True — только запомнить, не уведомлять."""
        ...


class BaseConnector(ABC):
    marketplace: str = ""

    def __init__(self, db: Database, sink: EventSink):
        self.db = db
        self.sink = sink

    @abstractmethod
    async def poll_once(self) -> int:
        """Один цикл опроса. Возвращает число принятых новых уведомлений."""
        raise NotImplementedError

    async def reset(self) -> None:
        """Сброс состояния подключения (переинициализация сессии)."""
        return None

    async def check_auth(self) -> str:
        """Проверка авторизации. Возвращает имя аккаунта/пустую строку."""
        return ""
