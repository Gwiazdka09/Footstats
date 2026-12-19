"""Regresje z przeglądu Gemini modułu scrapers-6 (19.12)."""


def test_sofascore_odds_respektuje_blokade(monkeypatch):
    from unittest.mock import MagicMock
    from footstats.scrapers import sofascore_odds as so
    monkeypatch.setattr(so, "PLAYWRIGHT_OK", True)
    monkeypatch.setattr(so, "sofascore_zablokowany", lambda: True)
    szukaj = MagicMock()
    monkeypatch.setattr(so, "find_team_id", szukaj)
    assert so.fetch_odds("Legia", "Lech", "2026-12-19", page=MagicMock()) is None
    szukaj.assert_not_called()
