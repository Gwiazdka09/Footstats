"""Sprzątanie Playwrighta: p.stop() zawsze, nazwy screenshotów bez ':' (Windows)."""
from unittest.mock import MagicMock

import pytest

from footstats.scrapers import base_playwright as bp
from footstats.scrapers import sofascore_odds as so


def test_browser_context_wola_stop_gdy_close_rzuca_nie_playwrightowy_wyjatek(monkeypatch):
    p = MagicMock()
    browser = MagicMock()
    browser.close.side_effect = RuntimeError("close padl")
    p.chromium.launch.return_value = browser
    monkeypatch.setattr(bp, "sync_playwright", lambda: MagicMock(start=lambda: p))

    with pytest.raises(RuntimeError, match="close padl"):
        with bp.browser_context():
            pass

    p.stop.assert_called_once()


def test_browser_context_wola_stop_przy_wyjatku_w_tresci(monkeypatch):
    p = MagicMock()
    monkeypatch.setattr(bp, "sync_playwright", lambda: MagicMock(start=lambda: p))

    with pytest.raises(ValueError):
        with bp.browser_context():
            raise ValueError("x")

    p.stop.assert_called_once()


@pytest.mark.parametrize("blad", [bp.PWTimeout, bp.PWError])
def test_screenshot_bez_dwukropka_w_nazwie(monkeypatch, blad):
    page = MagicMock()
    ctx = MagicMock()
    ctx.new_page.return_value = page
    browser = MagicMock()
    browser.new_context.return_value = ctx

    with pytest.raises(blad):
        with bp.page_context(browser):
            raise blad("boom")

    sciezka = page.screenshot.call_args.kwargs["path"]
    assert ":" not in sciezka


def test_sofascore_fetch_odds_wola_stop_gdy_browser_close_rzuca(monkeypatch):
    p = MagicMock()
    browser = MagicMock()
    browser.close.side_effect = RuntimeError("close padl")
    monkeypatch.setattr(so, "PLAYWRIGHT_OK", True)
    monkeypatch.setattr(so, "_sofa_session", lambda: (p, browser, object()))
    monkeypatch.setattr(so, "find_team_id", lambda team, page: None)

    with pytest.raises(RuntimeError, match="close padl"):
        so.fetch_odds("A", "B", "2026-06-21")

    p.stop.assert_called_once()
