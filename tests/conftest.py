import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from marketotify.config import Settings
from marketotify.db import Database
from marketotify.models import IncomingMessage


@pytest.fixture()
def db(tmp_path):
    database = Database(str(tmp_path / "notify.db"))
    yield database
    database.close()


@pytest.fixture()
def settings():
    return Settings(
        telegram_bot_token="123456:" + "a" * 35,
        telegram_chat_id=4242,
        funpay_enabled=True,
        funpay_golden_key="golden-test",
        playerok_enabled=True,
        playerok_api_token="plk_test_token",
    )


def make_event(**overrides) -> IncomingMessage:
    base = dict(
        marketplace="funpay",
        account_id="111",
        chat_id="555",
        message_id="1001",
        sender_id="222",
        sender_name="Buyer123",
        text="Здравствуйте, товар ещё в наличии?",
        timestamp=1700000000.0,
        chat_url="https://funpay.com/chat/?node=555",
    )
    base.update(overrides)
    return IncomingMessage(**base)
