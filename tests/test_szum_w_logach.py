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


def test_brak_biblioteki_embeddingow_zglaszany_raz_bez_ostrzezenia(monkeypatch, caplog):
    conn = MagicMock()
    conn.__enter__.return_value.execute.return_value.fetchone.return_value = {"id": 1}
    monkeypatch.setattr("footstats.utils.db.connect", lambda: conn)
    monkeypatch.setitem(sys.modules, "footstats.ai.rag_embeddings", None)  # ImportError
    pma._zglos_brak_embeddingow.cache_clear()
    with caplog.at_level(logging.INFO):
        for i in range(3):
            pma._zapisz_feedback(i, {}, "powod")
    wpisy = [r for r in caplog.records if "[RAG]" in r.message]
    assert len(wpisy) == 1 and wpisy[0].levelno == logging.INFO
