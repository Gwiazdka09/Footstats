"""Dopasowanie meczu w scraperze kursów: obie strony przez team_similarity, nie podciąg."""
import json
from datetime import datetime

import pytest

from footstats.scrapers import kursy


def _mecz(g, a):
    return {"gospodarz": g, "goscie": a, "k1": 2.0, "kX": 3.0, "k2": 4.0}


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(kursy, "CACHE_DIR", tmp_path)

    def zapisz(mecze):
        dzis = datetime.now().strftime("%Y%m%d")
        (tmp_path / f"liga_{dzis}.json").write_text(json.dumps(mecze), encoding="utf-8")

    return zapisz


def test_cache_dopasowuje_te_sama_pare(cache):
    cache([_mecz("Arsenal", "Chelsea")])
    assert kursy.najlepszy_kurs_z_cache("Arsenal FC", "Chelsea FC") == {
        "k1": 2.0, "kX": 3.0, "k2": 4.0}


def test_cache_odrzuca_rezerwy(cache):
    cache([_mecz("Legia II", "Lech II")])
    assert kursy.najlepszy_kurs_z_cache("Legia", "Lech") is None


def test_cache_akceptuje_rezerwy_gdy_obie_strony_maja_znacznik(cache):
    cache([_mecz("Legia II", "Lech II")])
    assert kursy.najlepszy_kurs_z_cache("Legia II", "Lech II") is not None


def test_cache_pusta_nazwa_nie_pasuje_do_niczego(cache):
    cache([_mecz("", "")])
    assert kursy.najlepszy_kurs_z_cache("Arsenal", "Chelsea") is None
    assert kursy.najlepszy_kurs_z_cache("", "") is None


def test_cache_krotki_podciag_nie_pasuje(cache):
    cache([_mecz("Manchester United", "Liverpool")])
    assert kursy.najlepszy_kurs_z_cache("Manchester City", "Liverpool") is None


def test_szukaj_kursy_meczu_odrzuca_rezerwy(monkeypatch):
    monkeypatch.setattr(kursy, "scrape_betexplorer", lambda liga: [_mecz("Legia II", "Lech II")])
    assert kursy.szukaj_kursy_meczu("Legia", "Lech") is None


def test_szukaj_kursy_meczu_dopasowuje(monkeypatch):
    monkeypatch.setattr(kursy, "scrape_betexplorer", lambda liga: [_mecz("Arsenal", "Chelsea")])
    assert kursy.szukaj_kursy_meczu("Arsenal", "Chelsea") is not None
