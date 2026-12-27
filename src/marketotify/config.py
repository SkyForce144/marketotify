from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .security import mask_secret
from .slack_client import valid_slack_webhook


def _load_dotenv(path: Path) -> None:
    """Минимальный парсер .env без внешних зависимостей (KEY=VALUE)."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return float(raw)


def _env_ids(name: str) -> tuple[int, ...]:
    raw = os.getenv(name, "")
    out: list[int] = []
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if part:
            out.append(int(part))
    return tuple(out)


@dataclass(frozen=True)
class Settings:
    telegram_bot_token: str = ""
    telegram_chat_id: int = 0
    telegram_admin_ids: tuple[int, ...] = ()

    slack_enabled: bool = False
    slack_webhook_url: str = ""
    slack_include_message_text: bool = False

    funpay_enabled: bool = False
    funpay_golden_key: str = ""
    funpay_user_agent: str = ""
    funpay_poll_interval: float = 3.0

    playerok_enabled: bool = False
    playerok_api_token: str = ""
    playerok_poll_interval: float = 5.0
    playerok_page_size: int = 24

    timezone_offset_hours: float = 5.0
    db_path: str = "data/notify.db"
    log_dir: str = "logs"
    log_level: str = "INFO"
    outbox_max_attempts: int = 8
    catch_up_max_age: float = 86400.0
    # Оповещать о восстановлении подключения, только если сбой длился не меньше
    # этого времени (сек). Короткие сетевые всплески игнорируются, чтобы не спамить.
    recovery_alert_min_seconds: float = 180.0

    @property
    def admin_ids(self) -> set[int]:
        ids = set(self.telegram_admin_ids)
        if self.telegram_chat_id:
            ids.add(self.telegram_chat_id)
        return ids

    def validate(self) -> list[str]:
        problems: list[str] = []
        if not self.telegram_bot_token:
            problems.append("TELEGRAM_BOT_TOKEN не задан")
        if not self.telegram_chat_id:
            problems.append("TELEGRAM_CHAT_ID не задан")
        if self.slack_enabled and not valid_slack_webhook(self.slack_webhook_url):
            problems.append("SLACK_ENABLED=true, но SLACK_WEBHOOK_URL не является действительным HTTPS webhook Slack")
        if self.funpay_enabled and not self.funpay_golden_key:
            problems.append("FUNPAY_ENABLED=true, но FUNPAY_GOLDEN_KEY пуст")
        if self.playerok_enabled and not self.playerok_api_token:
            problems.append("PLAYEROK_ENABLED=true, но PLAYEROK_API_TOKEN пуст")
        if not self.funpay_enabled and not self.playerok_enabled:
            problems.append("Не включена ни одна площадка (FUNPAY_ENABLED/PLAYEROK_ENABLED)")
        return problems

    def summary(self) -> str:
        return "\n".join(
            [
                f"Telegram token: {mask_secret(self.telegram_bot_token)}",
                f"Telegram chat_id: {self.telegram_chat_id or '(не задан)'}",
                f"Admin IDs: {sorted(self.admin_ids) or '(не заданы)'}",
                f"Slack: enabled={self.slack_enabled} webhook={'(configured)' if self.slack_webhook_url else '(не задан)'} include_text={self.slack_include_message_text}",
                f"FunPay: enabled={self.funpay_enabled} key={mask_secret(self.funpay_golden_key)} poll={self.funpay_poll_interval}s",
                f"PlayerOK: enabled={self.playerok_enabled} token={mask_secret(self.playerok_api_token)} poll={self.playerok_poll_interval}s",
                f"Timezone offset: UTC{self.timezone_offset_hours:+g}",
                f"DB: {self.db_path}",
            ]
        )


def load_settings(env_file: str | Path = ".env") -> Settings:
    _load_dotenv(Path(env_file))
    chat_raw = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    return Settings(
        telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_chat_id=int(chat_raw) if chat_raw.lstrip("-").isdigit() else 0,
        telegram_admin_ids=_env_ids("TELEGRAM_ADMIN_IDS"),
        slack_enabled=_env_bool("SLACK_ENABLED", False),
        slack_webhook_url=os.getenv("SLACK_WEBHOOK_URL", "").strip(),
        slack_include_message_text=_env_bool("SLACK_INCLUDE_MESSAGE_TEXT", False),
        funpay_enabled=_env_bool("FUNPAY_ENABLED", False),
        funpay_golden_key=os.getenv("FUNPAY_GOLDEN_KEY", "").strip(),
        funpay_user_agent=os.getenv(
            "FUNPAY_USER_AGENT",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36",
        ),
        funpay_poll_interval=_env_float("FUNPAY_POLL_INTERVAL", 3.0),
        playerok_enabled=_env_bool("PLAYEROK_ENABLED", False),
        playerok_api_token=os.getenv("PLAYEROK_API_TOKEN", "").strip(),
        playerok_poll_interval=_env_float("PLAYEROK_POLL_INTERVAL", 5.0),
        playerok_page_size=_env_int("PLAYEROK_PAGE_SIZE", 24),
        timezone_offset_hours=_env_float("TIMEZONE_OFFSET_HOURS", 5.0),
        db_path=os.getenv("DB_PATH", "data/notify.db"),
        log_dir=os.getenv("LOG_DIR", "logs"),
        log_level=os.getenv("LOG_LEVEL", "INFO"),
        outbox_max_attempts=_env_int("OUTBOX_MAX_ATTEMPTS", 8),
        catch_up_max_age=_env_float("CATCH_UP_MAX_AGE", 86400.0),
        recovery_alert_min_seconds=_env_float("RECOVERY_ALERT_MIN_SECONDS", 180.0),
    )
