"""`_znajdz_wynik` pobiera statystyki (2 requesty HTTP) tylko dla dopasowanego meczu."""
from __future__ import annotations

from footstats.scrapers import results_updater as ru


def _fix(fid: int, home: str, away: str) -> dict:
    return {
        "fixture": {"id": fid, "status": {"short": "FT"}},
        "teams": {"home": {"name": home}, "away": {"name": away}},
        "goals": {"home": 2, "away": 1},
        "score": {},
    }


def test_stats_pobierane_tylko_dla_dopasowanego_meczu(monkeypatch):
    wywolania: list[int] = []

    def _stats(klucz: str, fid: int) -> dict:
        wywolania.append(fid)
        return {"xG": fid}

    monkeypatch.setattr(ru, "_fetch_match_stats", _stats)
    fixtures = [
        _fix(1, "Arsenal", "Chelsea"),
        _fix(2, "Wisla Krakow", "Cracovia"),
        _fix(3, "Legia Warszawa", "Lech Poznan"),
        _fix(4, "Real Madrid", "Barcelona"),
        _fix(5, "Bayern", "Dortmund"),
    ]
    pending = {"team_home": "Legia Warszawa", "team_away": "Lech Poznan"}

    assert ru._znajdz_wynik(pending, fixtures, api_key="k") == ("2-1", {"xG": 3})
    assert wywolania == [3]
