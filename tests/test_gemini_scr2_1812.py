"""Znaleziska Gemini z przeglądu modułu scrapers-2 (docs/gemini_review.md, 2026-12-18)."""
import json

import requests

from footstats.scrapers.sources.base import MatchData


# G-scrapers-2-5: komplet 1X2 albo nic.
def test_bzzoiro_niepelne_1x2_odrzucone():
    from footstats.scrapers.bzzoiro import _pred_ml_z_v2
    assert _pred_ml_z_v2({"match_result": {"prob_home": 60}}) is None
    pelne = _pred_ml_z_v2({"match_result": {"prob_home": 50, "prob_draw": 25, "prob_away": 25}})
    assert pelne is not None
    assert pelne["prob_draw"] == 25 and pelne["prob_away_win"] == 25


# G-scrapers-2-3: głos = unikalne źródło; błąd źródła logowany.
def _m(src, h, a):
    return MatchData(source=src, home="Lech", away="Legia", date="2026-12-18",
                     status="finished", ft_home=h, ft_away=a, ht_home=None, ht_away=None)


def test_consensus_dubel_zrodla_nie_przeglosowuje(monkeypatch):
    from footstats.scrapers.sources import aggregator as ag
    dane = {"espn": [_m("espn", 1, 0), _m("espn", 1, 0)], "tsdb": [_m("tsdb", 2, 0)]}
    monkeypatch.setattr(ag, "fetch_all", lambda date: dane)
    assert ag.consensus_result("Lech", "Legia", "2026-12-18") is None


def test_fetch_all_loguje_i_lapie_blad_sieci(monkeypatch, caplog):
    from footstats.scrapers.sources import aggregator as ag

    class _Zle:
        name = "zle"

        def fetch(self, date):
            raise requests.ConnectionError("x")
    monkeypatch.setattr(ag, "get_sources", lambda: [_Zle()])
    assert ag.fetch_all("2026-12-18") == {"zle": []}
    assert "zle" in caplog.text


# G-scrapers-2-1: cache TheSportsDB tylko dla dnia zamkniętego i poprawnego JSON-a.
class _Resp:
    def __init__(self, tekst):
        self.text = tekst

    def raise_for_status(self):
        pass


def _tsdb(monkeypatch, tmp_path, tekst):
    from footstats.scrapers.sources import thesportsdb_source as t
    monkeypatch.setattr(t, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(t.requests, "get", lambda *a, **k: _Resp(tekst))
    return t.TheSportsDBSource.__new__(t.TheSportsDBSource), t


def test_tsdb_nie_cacheuje_meczu_w_trakcie(monkeypatch, tmp_path):
    src, t = _tsdb(monkeypatch, tmp_path, json.dumps({"events": [{"strStatus": "NS"}]}))
    src._api_key = "3"
    src._pobierz_json("2026-12-18")
    assert not (tmp_path / "2026-12-18.json").exists()


def test_tsdb_nie_cacheuje_zepsutego_jsona(monkeypatch, tmp_path):
    import pytest
    src, t = _tsdb(monkeypatch, tmp_path, "<html>limit</html>")
    src._api_key = "3"
    with pytest.raises(ValueError):
        src._pobierz_json("2026-12-18")
    assert not (tmp_path / "2026-12-18.json").exists()


def test_tsdb_cacheuje_dzien_zamkniety(monkeypatch, tmp_path):
    src, t = _tsdb(monkeypatch, tmp_path, json.dumps({"events": [{"strStatus": "Match Finished",
                                                                       "intHomeScore": "1", "intAwayScore": "0"}]}))
    src._api_key = "3"
    if "Match Finished" not in t._STATUSY_ZAKONCZONE:
        status = next(iter(t._STATUSY_ZAKONCZONE))
        src2, _ = _tsdb(monkeypatch, tmp_path, json.dumps({"events": [{"strStatus": status,
                                                                  "intHomeScore": "1", "intAwayScore": "0"}]}))
        src2._api_key = "3"
        src2._pobierz_json("2026-12-18")
    else:
        src._pobierz_json("2026-12-18")
    assert (tmp_path / "2026-12-18.json").exists()


# G-scrapers-2-6: football-data graceful na ISO i złej dacie.
def test_footballdata_iso_i_zla_data(monkeypatch):
    from footstats.scrapers.sources.footballdata_source import FootballDataSource
    src = FootballDataSource.__new__(FootballDataSource)
    daty = []
    monkeypatch.setattr(src, "_fetch_liga", lambda kod_liga, sezon, date: daty.append(date) or [])
    src.fetch("2026-12-18T18:00:00Z")
    assert set(daty) == {"2026-12-18"}
    assert src.fetch("zla-data") == []


# G-scrapers-2-9: redCards perMatch nie dzielone drugi raz.
def test_sedzia_red_per_match(monkeypatch):
    from footstats.scrapers.teamnews import sedzia as s
    monkeypatch.setattr(s, "_wartosci", lambda surowy: surowy)
    wynik = s.statystyki_sedziego({
        "matches": {"value": 20, "valueType": "total"},
        "redCards": {"value": 0.1, "valueType": "perMatch"},
    })
    assert wynik["avg_red"] == 0.1


# Sourcery #151: FT bez wyniku nie trafia do cache.
def test_tsdb_nie_cacheuje_ft_bez_wyniku(monkeypatch, tmp_path):
    status = "FT"
    src, t = _tsdb(monkeypatch, tmp_path, json.dumps(
        {"events": [{"strStatus": status, "intHomeScore": None, "intAwayScore": None}]}))
    src._api_key = "3"
    src._pobierz_json("2026-12-18")
    assert not (tmp_path / "2026-12-18.json").exists()


# Sourcery #151: źródło sprzeczne samo ze sobą nie głosuje.
def test_consensus_zrodlo_sprzeczne_nie_glosuje(monkeypatch):
    from footstats.scrapers.sources import aggregator as ag
    dane = {"espn": [_m("espn", 1, 0), _m("espn", 2, 0)],
            "tsdb": [_m("tsdb", 2, 0)], "fd": [_m("fd", 1, 0)]}
    monkeypatch.setattr(ag, "fetch_all", lambda date: dane)
    # bez espn: 1-0 (fd) vs 2-0 (tsdb) = remis głosów → brak rozstrzygnięcia
    assert ag.consensus_result("Lech", "Legia", "2026-12-18") is None


# Log awarii TheSportsDB nie może zawierać klucza API (jest w ścieżce URL).
def test_tsdb_log_bez_klucza(monkeypatch, caplog):
    from footstats.scrapers.sources import thesportsdb_source as t
    src = t.TheSportsDBSource.__new__(t.TheSportsDBSource)
    src._api_key = "TAJNY123"

    def _boom(date):
        raise requests.ConnectionError("https://x/api/v1/json/TAJNY123/eventsday.php")
    monkeypatch.setattr(src, "_pobierz_json", _boom)
    assert src.fetch("2026-12-18") == []
    assert "TAJNY123" not in caplog.text
    assert "ConnectionError" in caplog.text
