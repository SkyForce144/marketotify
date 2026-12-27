from __future__ import annotations

import hashlib
from dataclasses import dataclass, field


@dataclass(frozen=True)
class IncomingMessage:
    """Нормализованное входящее сообщение площадки (read-only наблюдение)."""

    marketplace: str  # "funpay" | "playerok"
    account_id: str
    chat_id: str
    message_id: str
    sender_id: str | None
    sender_name: str
    text: str
    timestamp: float  # epoch seconds; у FunPay может быть временем обнаружения
    chat_url: str | None = None
    item_name: str | None = None
    order_id: str | None = None
    attachments: tuple[str, ...] = ()
    is_system: bool = False

    @property
    def event_key(self) -> str:
        raw = "|".join(
            [
                self.marketplace,
                str(self.account_id),
                str(self.chat_id),
                str(self.message_id),
            ]
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def is_own(self, account_id: str) -> bool:
        return self.sender_id is not None and str(self.sender_id) == str(account_id)


@dataclass
class ConnectorHealth:
    marketplace: str
    status: str = "init"  # ok | error | auth_failed | disabled
    last_ok_at: float | None = None
    last_error: str | None = None
    consecutive_errors: int = 0


class AuthError(RuntimeError):
    """Авторизация площадки недействительна (cookies/token)."""


class RateLimitError(RuntimeError):
    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class ConnectorError(RuntimeError):
    """Временная/прочая ошибка коннектора."""
