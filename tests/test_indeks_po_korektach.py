"""KROK 4 ma widziec kandydata PO korektach, nie z KROKU 1 (24.12.2026)."""
from __future__ import annotations

import inspect

from footstats import daily_agent as da
from footstats.core.daily_phases import _synchronizuj_pred


def _para(pw: float = 60.0) -> tuple[dict, dict]:
    w = {"gospodarz": "Arsenal", "goscie": "Chelsea", "pw": pw, "odds": {},
         "pred": {"p_wygrana": pw}}
    indeks = {(da._norm("Arsenal"), da._norm("Chelsea")): {
        "gospodarz": "Arsenal", "goscie": "Chelsea", "liga": "PL", "data": "2026-12-26",
        "pred": w["pred"], "odds": w["odds"]}}
    return w, indeks


def test_indeks_dostaje_prawdopodobienstwa_i_kursy_po_korektach():
    w, indeks = _para()
    w["pw"] = 35.0
    _synchronizuj_pred(w)
    w["odds"] = {"home": 1.9}
    da._odswiez_indeks(indeks, [w])
    wpis = next(iter(indeks.values()))
    assert wpis["pred"]["p_wygrana"] == 35.0
    assert wpis["odds"] == {"home": 1.9}


def test_noga_po_korekcie_ponizej_progu_odpada():
    w, indeks = _para()
    w["odds"] = {"home": 1.9}
    da._odswiez_indeks(indeks, [w])
    noga = {"mecz": "Arsenal vs Chelsea", "typ": "1"}
    assert da._weryfikuj_noge(dict(noga), indeks, []) is not None
    w["pw"] = 20.0
    _synchronizuj_pred(w)
    da._odswiez_indeks(indeks, [w])
    assert da._weryfikuj_noge(dict(noga), indeks, []) is None


def test_roznica_modeli_trafia_na_noge():
    w, indeks = _para()
    w["odds"], w["roznica_modeli"] = {"home": 1.9}, 27.5
    da._odswiez_indeks(indeks, [w])
    z = da._weryfikuj_noge({"mecz": "Arsenal vs Chelsea", "typ": "1"}, indeks, [])
    assert z["roznica_modeli"] == 27.5


def test_kandydat_spoza_indeksu_nie_wywraca():
    _, indeks = _para()
    da._odswiez_indeks(indeks, [{"gospodarz": "X", "goscie": "Y"}])
    assert len(indeks) == 1


def test_main_odswieza_indeks_przed_kursami_live():
    zrodlo = inspect.getsource(da.main)
    assert zrodlo.index("_odswiez_indeks(indeks, wyniki)") < zrodlo.index("_odswiez_kursy_live(")
