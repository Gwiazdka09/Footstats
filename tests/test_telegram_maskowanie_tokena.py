"""G-du-5: wyjątki requests zawierają URL z tokenem — nie wolno go logować."""
from __future__ import annotations

import logging
from unittest.mock import patch

import requests

TOKEN = "123456:SEKRETNY-token_ABC"


def _blad() -> requests.ConnectionError:
    return requests.ConnectionError(
        f"HTTPSConnectionPool: Max retries exceeded with url: /bot{TOKEN}/sendMessage")


def test_send_nie_loguje_tokena(monkeypatch, caplog):
    from footstats.utils import telegram_notify as tn
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    with patch.object(tn.requests, "post", side_effect=_blad()), \
            caplog.at_level(logging.DEBUG):
        assert tn._send("x") is False
    assert TOKEN not in caplog.text
    assert "ConnectionError" in caplog.text and "***" in caplog.text


def test_bot_reply_nie_loguje_tokena(monkeypatch, caplog):
    from footstats import telegram_bot as tb
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    with patch.object(tb.requests, "post", side_effect=_blad()), \
            caplog.at_level(logging.DEBUG):
        tb._reply(1, "x")
    assert TOKEN not in caplog.text
    assert "***" in caplog.text


def test_bot_get_updates_nie_loguje_tokena(monkeypatch, caplog):
    from footstats import telegram_bot as tb
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    with patch.object(tb.requests, "get", side_effect=_blad()), \
            caplog.at_level(logging.DEBUG):
        assert tb._get_updates() == []
    assert TOKEN not in caplog.text
