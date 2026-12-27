from __future__ import annotations

import re
from urllib.parse import urlsplit

import httpx


def valid_slack_webhook(url: str) -> bool:
    try:
        p = urlsplit(url)
        return (p.scheme == 'https' and p.netloc in {'hooks.slack.com', 'hooks.slack-gov.com'}
                and not p.query and not p.fragment
                and bool(re.fullmatch(r'/services/[A-Za-z0-9]+/[A-Za-z0-9]+/[A-Za-z0-9_-]+', p.path)))
    except ValueError:
        return False


class SlackError(RuntimeError):
    def __init__(self, message: str, *, retry_after: float | None = None,
                 unknown: bool = False, permanent: bool = False):
        super().__init__(message)
        self.retry_after = retry_after
        self.unknown = unknown
        self.permanent = permanent


class SlackWebhook:
    """Incoming Webhook: отдельная отправка, без доступа к чтению Slack."""
    def __init__(self, url: str, *, transport: httpx.AsyncBaseTransport | None = None):
        if not valid_slack_webhook(url):
            raise ValueError("Неверный Slack webhook URL")
        self._url = url
        self._client = httpx.AsyncClient(timeout=10, follow_redirects=False, transport=transport)

    async def close(self) -> None:
        await self._client.aclose()

    async def send(self, payload: dict) -> None:
        try:
            response = await self._client.post(self._url, json=payload)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            raise SlackError("Slack: соединение не установлено") from None
        except httpx.HTTPError:
            # Неизвестно, дошло ли сообщение. Не повторяем во избежание дубля.
            raise SlackError("Slack: неопределённый результат запроса", unknown=True) from None
        if response.status_code == 200 and response.text.strip() == "ok":
            return
        if response.status_code == 429:
            try:
                delay = max(1.0, float(response.headers.get("Retry-After", "30")))
                if not delay < float("inf"):
                    delay = 30.0
            except ValueError:
                delay = 30.0
            raise SlackError("Slack HTTP 429", retry_after=delay)
        if 400 <= response.status_code < 500:
            raise SlackError(f"Slack HTTP {response.status_code}", permanent=True)
        # HTTP 5xx, unexpected response, or proxy: do not assume non-delivery.
        raise SlackError(f"Slack HTTP {response.status_code}: доставка неизвестна", unknown=True)
