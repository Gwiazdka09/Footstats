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


def test_http_get_uszkodzony_json_daje_none(monkeypatch):
    from unittest.mock import MagicMock
    from footstats.scrapers import base
    r = MagicMock(status_code=200)
    r.json.side_effect = ValueError("Expecting value")
    monkeypatch.setattr(base, "_rate_guard", lambda: None)
    monkeypatch.setattr(base.requests, "get", lambda *a, **k: r)
    assert base._http_get("/competitions", {}, {}) is None


def test_http_get_chunked_encoding_daje_none(monkeypatch):
    import requests
    from footstats.scrapers import base
    monkeypatch.setattr(base, "_rate_guard", lambda: None)

    def _rzuc(*a, **k):
        raise requests.exceptions.ChunkedEncodingError("przerwane")

    monkeypatch.setattr(base.requests, "get", _rzuc)
    assert base._http_get("/competitions", {}, {}) is None
