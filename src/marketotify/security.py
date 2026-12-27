from __future__ import annotations

import os
import re
import stat


def mask_secret(value: str | None) -> str:
    if not value:
        return "(не задан)"
    value = str(value)
    if len(value) <= 8:
        return "***"
    return value[:4] + "..." + value[-2:]


_TOKEN_RE = re.compile(r"\d{5,}:[A-Za-z0-9_-]{20,}")
_BOT_URL_RE = re.compile(r"(https?://api\.telegram\.org/bot)[^/\s'\"]+", re.I)
_GOLDEN_RE = re.compile(r"golden_key=[^;\s'\"]+", re.I)
_BEARER_RE = re.compile(r"Bearer\s+[A-Za-z0-9_\-\.]+", re.I)
_SLACK_URL_RE = re.compile(r"https://hooks\.slack(?:-gov)?\.com/services/[^\s\'\"]+", re.I)
_PLK_RE = re.compile(r"plk_[A-Za-z0-9_\-]+", re.I)


def sanitize(text: object) -> str:
    """Убирает секреты из текста перед логами/ошибками/уведомлениями."""
    s = str(text)
    s = _BOT_URL_RE.sub(r"\1<redacted>", s)
    s = _TOKEN_RE.sub("<telegram-token>", s)
    s = _GOLDEN_RE.sub("golden_key=<redacted>", s)
    s = _BEARER_RE.sub("Bearer <redacted>", s)
    s = _SLACK_URL_RE.sub("<slack-webhook>", s)
    s = _PLK_RE.sub("plk_<redacted>", s)
    return s


def secure_chmod(path: str) -> None:
    """На POSIX ограничивает права файла (0600). На Windows — no-op."""
    try:
        if os.name == "posix":
            os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass
