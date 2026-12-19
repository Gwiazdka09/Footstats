"""Regresje z przeglądu Gemini modułu scrapers-4 (19.12)."""
from unittest.mock import MagicMock

import pytest

fs = pytest.importorskip("footstats.scrapers.form_scraper")


def _pw_timeout():
    # fs.PWError = błąd Playwrighta albo zastępnik, gdy CI go nie ma ([scraper] nieinstalowany)
    try:
        from playwright.sync_api import TimeoutError as PWTimeout
        return PWTimeout("Timeout 12000ms exceeded")
    except ImportError:
        return fs.PWError("Timeout 12000ms exceeded")


def test_sofa_fetch_timeout_playwrighta_daje_none():
    page = MagicMock()
    page.goto.side_effect = _pw_timeout()
    assert fs._sofa_fetch(page, "/team/1/events/last/0") is None


def test_flashscore_timeout_playwrighta_daje_none(monkeypatch):
    monkeypatch.setattr(fs, "_load_cache", lambda k: None)
    monkeypatch.setattr(fs, "_szukaj_druzyny_flashscore", lambda n: {"id": "x"})
    monkeypatch.setattr(fs, "_url_wynikow_flashscore", lambda d: "https://example.invalid/wyniki")
    monkeypatch.setattr(fs.time, "sleep", lambda s: None)
    page = MagicMock()
    page.goto.side_effect = _pw_timeout()
    assert fs.get_form_flashscore("Legia", page=page) is None


def test_sofa_session_blad_startu_daje_none(monkeypatch):
    p = MagicMock()
    p.chromium.launch.side_effect = _pw_timeout()
    monkeypatch.setattr(fs, "sync_playwright", lambda: MagicMock(start=lambda: p), raising=False)
    monkeypatch.setattr(fs, "PLAYWRIGHT_OK", True)
    assert fs._sofa_session() is None
    p.stop.assert_called_once()


def test_find_team_id_pomija_zawodnika(monkeypatch):
    monkeypatch.setattr(fs, "_load_cache", lambda k: None)
    monkeypatch.setattr(fs, "_save_cache", lambda k, d: None)
    wynik = {"results": [
        {"type": "player", "entity": {"id": 999, "name": "Legia Gracz", "sport": {"slug": "football"}}},
        {"type": "team", "entity": {"id": 7, "name": "Legia Warszawa", "sport": {"slug": "football"}}},
    ]}
    monkeypatch.setattr(fs, "_sofa_fetch", lambda page, path: wynik)
    assert fs.find_team_id("Legia Warszawa", page=MagicMock()) == 7


def test_h2h_nie_myli_klubow_z_tym_samym_prefiksem(monkeypatch):
    mecze = [
        {"opponent": "Wisla Plock", "score": "1:0"},
        {"opponent": "Wisla Krakow", "score": "2:2"},
    ]
    home = {**fs._empty_form("Legia Warszawa"), "form": ["W", "D"], "matches": mecze}
    away = {**fs._empty_form("Wisla Krakow"), "form": ["L"]}
    monkeypatch.setattr(fs, "PLAYWRIGHT_OK", True)
    monkeypatch.setattr(fs, "sofascore_zablokowany", lambda: True)
    monkeypatch.setattr(fs, "get_form_flashscore", lambda n: home if n == "Legia Warszawa" else away)
    wynik = fs.pobierz_forme_meczu("Legia Warszawa", "Wisla Krakow")
    assert [m["opponent"] for m in wynik["h2h"]] == ["Wisla Krakow"]
