"""Powtarzane co przebieg ostrzeżenia o znanym stanie zasłaniają prawdziwe awarie."""
import logging
import sys
from unittest.mock import MagicMock

import pytest
import requests

from footstats.ai import post_match_analyzer as pma
from footstats.scrapers.sources import thesportsdb_source as tsdb


@pytest.fixture
def siec(monkeypatch, tmp_path):
    """Atrapa sieci: zwraca listę wywołań i pozwala ustawić kod odpowiedzi."""
    stan = {"kod": 403, "wywolania": 0}

    def _get(*a, **k):
        stan["wywolania"] += 1
        odp = requests.Response()
        odp.status_code = stan["kod"]
        odp._content = b'{"events": []}'
        return odp

    monkeypatch.setattr(tsdb.requests, "get", _get)
    monkeypatch.setattr(tsdb, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(tsdb, "_odmowa_do", {})
    return stan


def test_po_odmowie_nie_pyta_ponownie(siec, caplog):
    with caplog.at_level(logging.WARNING):
        for dzien in ("2026-12-23", "2026-12-24", "2026-12-23"):
            assert tsdb.TheSportsDBSource().fetch(dzien) == []
    assert siec["wywolania"] == 1
    assert sum("odmowa dostępu" in r.message for r in caplog.records) == 1


def test_po_przerwie_pyta_znowu(siec, monkeypatch):
    zegar = {"t": 1000.0}
    monkeypatch.setattr(tsdb.time, "monotonic", lambda: zegar["t"])
    tsdb.TheSportsDBSource().fetch("2026-12-23")
    zegar["t"] += tsdb._PRZERWA_PO_ODMOWIE_S + 1
    tsdb.TheSportsDBSource().fetch("2026-12-23")
    assert siec["wywolania"] == 2


def test_chwilowa_awaria_nie_wylacza_zrodla(siec):
    siec["kod"] = 500
    for _ in range(2):
        tsdb.TheSportsDBSource().fetch("2026-12-23")
    assert siec["wywolania"] == 2


def test_odmowa_nie_odcina_zapisanych_dni(siec, tmp_path):
    (tmp_path / "2026-12-22.json").write_text(
        '{"events": [{"strHomeTeam": "Morocco", "strAwayTeam": "Haiti", "intHomeScore": "4",'
        ' "intAwayScore": "2", "strStatus": "FT"}]}', encoding="utf-8")
    zrodlo = tsdb.TheSportsDBSource()
    assert zrodlo.fetch("2026-12-24") == []
    assert len(zrodlo.fetch("2026-12-22")) == 1


@pytest.fixture
def zapis_wniosku(monkeypatch, caplog):
    """Zapisuje trzy wnioski przy podanym błędzie importu, zwraca wpisy [RAG]."""
    conn = MagicMock()
    conn.__enter__.return_value.execute.return_value.fetchone.return_value = {"id": 1}
    monkeypatch.setattr("footstats.utils.db.connect", lambda: conn)
    pma._zglos_brak_embeddingow.cache_clear()

    def _uruchom(blad: Exception) -> list[logging.LogRecord]:
        atrapa = MagicMock()
        atrapa.EmbeddingStore.return_value.upsert.side_effect = blad
        monkeypatch.setitem(sys.modules, "footstats.ai.rag_embeddings", atrapa)
        with caplog.at_level(logging.INFO):
            for i in range(3):
                pma._zapisz_feedback(i, {}, "powod")
        return [r for r in caplog.records if "[RAG]" in r.message]

    return _uruchom


def test_brak_biblioteki_embeddingow_zglaszany_raz_bez_ostrzezenia(zapis_wniosku):
    wpisy = zapis_wniosku(ModuleNotFoundError("brak", name="sentence_transformers"))
    assert len(wpisy) == 1 and wpisy[0].levelno == logging.INFO


@pytest.mark.parametrize("blad", [
    ModuleNotFoundError("brak", name="numpy"), ImportError("cannot import name"),
])
def test_inny_blad_importu_dalej_ostrzega(zapis_wniosku, blad):
    wpisy = zapis_wniosku(blad)
    assert len(wpisy) == 3 and all(r.levelno == logging.WARNING for r in wpisy)
