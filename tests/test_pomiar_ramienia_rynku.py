"""Pomiar „kursy czy Bzzoiro": reguła zapisana z góry i zakaz podglądania."""
import importlib.util
import math
from datetime import date
from pathlib import Path

import pytest

_PLIK = Path(__file__).resolve().parents[1] / "scripts" / "pomiar_ramienia_rynku.py"
_spec = importlib.util.spec_from_file_location("pomiar_ramienia_rynku", _PLIK)
prr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(prr)


def _wiersz(wynik="2-1", kursy=(60.0, 25.0, 15.0, 60.0), rynek=(40.0, 30.0, 30.0, 50.0)):
    pois = (50.0, 25.0, 25.0, 50.0)
    w = {"actual_result": wynik}
    for ramie, p in (("p_pois", pois), ("p_rynek", rynek), ("p_kursy", kursy)):
        w.update({f"{ramie}_{s}": v for s, v in zip(("home", "draw", "away", "o25"), p)})
    return w


def test_strata_to_log_loss_mieszanki_30_70():
    w = _wiersz()
    assert prr.strata_1x2(w, "p_kursy") == pytest.approx(-math.log(0.3 * 0.50 + 0.7 * 0.60))
    assert prr.strata_o25(w, "p_rynek") == pytest.approx(-math.log(0.50))


@pytest.mark.parametrize("wynik, p", [("0-0", 0.25), ("0-2", 0.3 * 0.25 + 0.7 * 0.15)])
def test_strata_bierze_wyjscie_ktore_zaszlo(wynik, p):
    assert prr.strata_1x2(_wiersz(wynik), "p_kursy") == pytest.approx(-math.log(p))


def test_nieczytelny_wynik_jest_pomijany():
    assert prr.strata_1x2(_wiersz("przelozony"), "p_kursy") is None
    assert prr.porownaj([_wiersz("przelozony")] * 3, prr.strata_1x2).n == 0


def test_dodatnia_poprawa_znaczy_ze_kursy_lepsze():
    wynik = prr.porownaj([_wiersz("2-1"), _wiersz("3-0"), _wiersz("0-0")], prr.strata_1x2)
    assert wynik.n == 3 and wynik.poprawa > 0


def test_ponizej_progu_raport_nie_zdradza_wyniku():
    tekst = prr.raport([_wiersz()] * (prr.PROG_N - 1))
    assert "399 z 400" in tekst
    assert "poprawa" not in tekst and "z=" not in tekst


def test_od_progu_raport_podaje_werdykt():
    wiersze = [_wiersz("2-1"), _wiersz("3-0"), _wiersz("1-0"), _wiersz("0-0")] * 100
    assert "Reguła SPEŁNIONA" in prr.raport(wiersze)


@pytest.mark.parametrize("x12, o25, ok", [
    ((0.003, 2.0), 0.0, True),
    ((0.0029, 5.0), 0.0, False),   # istotne, ale za małe
    ((0.010, 1.9), 0.0, False),    # duże, ale niepewne
    ((0.010, 3.0), -1.5, False),   # Over 2.5 gorszy
])
def test_regula_wymaga_wszystkich_warunkow(x12, o25, ok):
    assert prr.werdykt(prr.Porownanie(400, *x12), prr.Porownanie(400, 0.0, o25)) is ok


# ── pomiar wagi ─────────────────────────────────────────────────────────────

_TERMIN = prr.DATA_POMIARU_WAGI


@pytest.mark.parametrize("n, dzis", [(400, date(2027, 1, 3)), (199, _TERMIN)])
def test_waga_przed_terminem_lub_przy_malej_probie_jest_ukryta(n, dzis):
    tekst = prr.raport_wagi([_wiersz()] * n, dzis)
    assert "ukryty" in tekst and "z=" not in tekst


def test_waga_wybiera_wieksza_gdy_rynek_trafniejszy():
    trafny_rynek = (70.0, 20.0, 10.0, 70.0)
    wiersze = [_wiersz("2-1", rynek=trafny_rynek), _wiersz("3-0", rynek=(80.0, 15.0, 5.0, 75.0))]
    tekst = prr.raport_wagi(wiersze * 100, _TERMIN)
    assert "można zaproponować wagę 0.85" in tekst


def test_waga_zostaje_gdy_rynek_i_poisson_mowia_to_samo():
    zgodny = (50.0, 25.0, 25.0, 50.0)
    wiersze = [_wiersz("2-1", rynek=zgodny), _wiersz("0-0", rynek=zgodny)] * 100
    assert "zostaje 0.70" in prr.raport_wagi(wiersze, _TERMIN)
