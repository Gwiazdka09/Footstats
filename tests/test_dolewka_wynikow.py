"""Dolewka wyników rozegranych po zbudowaniu datasetu — bez sieci."""
import threading
from datetime import date

import pandas as pd
import pytest

from footstats.data import historical_loader as hl

DZIS = date(2026, 12, 24)


def _mecz(dzien: str, home: str, away: str, liga: str = "ENG-Premier League") -> dict:
    return {"date": pd.Timestamp(dzien), "league": liga, "home": home, "away": away,
            "hg": 2.0, "ag": 1.0, "result": "H"}


@pytest.fixture
def baza() -> pd.DataFrame:
    return pd.DataFrame([_mecz("2026-10-01", "A", "B"), _mecz("2026-12-14", "C", "D")])


def _podstaw(monkeypatch, *mecze: dict) -> None:
    ramki = [pd.DataFrame(list(mecze))] if mecze else []
    monkeypatch.setattr(hl, "_pobierz_biezace", lambda sezon: ramki)


def test_doklada_nowe_i_spoznione_bez_duplikatow(baza, monkeypatch):
    _podstaw(monkeypatch, _mecz("2026-12-14", "C", "D"), _mecz("2026-12-13", "E", "F"),
             _mecz("2026-12-20", "A", "C"))
    wynik = hl.dolej_swieze(baza, DZIS)
    assert list(wynik["home"]) == ["A", "E", "C", "A"]
    assert wynik["date"].is_monotonic_increasing


def test_pomija_przyszlosc_stare_mecze_i_nieznane_ligi(baza, monkeypatch):
    _podstaw(monkeypatch, _mecz("2026-12-26", "A", "D"), _mecz("2026-09-01", "B", "D"),
             _mecz("2026-12-20", "X", "Y", "XXX-Nowa"))
    assert hl.dolej_swieze(baza, DZIS) is baza


def test_zmiana_pisowni_u_zrodla_nie_dubluje_meczu(baza, monkeypatch):
    """Obraz zna klub jako „C”, źródło podaje już nową nazwę tego samego meczu."""
    from footstats.data import rozszczepienia
    monkeypatch.setattr(rozszczepienia, "wczytaj_mape",
                        lambda: {("ENG-Premier League", "C"): "C Nowa"})
    _podstaw(monkeypatch, _mecz("2026-12-14", "C Nowa", "D"))
    assert hl.dolej_swieze(baza, DZIS) is baza


def test_awaria_zrodla_zostawia_dataset(baza, monkeypatch, caplog):
    _podstaw(monkeypatch)
    assert hl.dolej_swieze(baza, DZIS) is baza
    assert "nic nie oddalo" in caplog.text


def test_awaria_jednego_pliku_nie_gubi_reszty(monkeypatch, caplog):
    def sezon(liga, kod, **siec):
        if liga == "E0":
            raise ValueError("zepsuty plik")
        return pd.DataFrame([_mecz("2026-12-20", liga, "Z")])

    monkeypatch.setattr(hl, "_download_fdco_season", sezon)
    monkeypatch.setattr(hl, "_download_fdco_new", lambda kraj, **siec: None)
    assert len(hl._pobierz_biezace("2627")) == len(hl.FDCO_LEAGUES) - 1
    assert "nie dojechalo" in caplog.text


def test_przekroczony_budzet_nie_blokuje(monkeypatch, caplog):
    stop = threading.Event()

    def wolny(*a, **k):
        stop.wait(5)

    monkeypatch.setattr(hl, "_DOLEWKA_BUDZET_S", 0.05)
    monkeypatch.setattr(hl, "_download_fdco_season", wolny)
    monkeypatch.setattr(hl, "_download_fdco_new", wolny)
    try:
        assert hl._pobierz_biezace("2627") == []
    finally:
        stop.set()
    assert "nie dojechalo" in caplog.text


def test_load_cached_domyslnie_nie_rusza_sieci(monkeypatch):
    monkeypatch.setattr(hl, "dolej_swieze", lambda df: pytest.fail("dolewka bez zgody"))
    assert len(hl.load_cached(z_af=False)) > 100_000
