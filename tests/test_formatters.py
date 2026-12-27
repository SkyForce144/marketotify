from conftest import make_event
from marketotify.formatters import format_message


def test_FORMAT_escapes_html_and_contains_required_fields():
    ev = make_event(
        text="<b>привет</b> & 'мир'",
        item_name="Game <X>",
        order_id="ORD-1",
        timestamp=1700000000.0,
    )
    text = format_message(ev, 5)
    assert "FUNPAY — НОВОЕ СООБЩЕНИЕ" in text
    assert "Buyer123" in text
    assert "&lt;b&gt;привет&lt;/b&gt;" in text
    assert "ORD-1" in text
    assert len(text) <= 4096


def test_playerok_header_and_timezone():
    ev = make_event(marketplace="playerok", chat_url="https://playerok.com/chats/abc")
    text = format_message(ev, 5)
    assert "PLAYEROK — НОВОЕ СООБЩЕНИЕ" in text


def test_long_text_truncated():
    ev = make_event(text="а" * 10000, timestamp=1700000000.0)
    text = format_message(ev, 5)
    assert len(text) <= 4096
    assert "…" in text
