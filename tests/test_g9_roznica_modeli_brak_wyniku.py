"""G-9: brak wyniku Bzzoiro to None — `roznica_modeli` go pomija, nie zmyśla."""
import logging

from footstats.core import daily_phases
from footstats.core.daily_phases import _oblicz_roznica_modeli
from footstats.core.decision_score import score_kandydat


def _k(**kw) -> dict:
    base = {"gosp": "A", "gosc": "B", "liga": "Testowa",
            "pw": 50.0, "pr": 30.0, "pp": 20.0}
    base.update(kw)
    return base


def test_brak_wyniku_nie_daje_roznicy():
    k = _k(wynik_g=None, wynik_a=None)
    _oblicz_roznica_modeli([k])
    assert "roznica_modeli" not in k


def test_brak_klucza_wyniku_nie_daje_roznicy():
    k = _k()
    _oblicz_roznica_modeli([k])
    assert "roznica_modeli" not in k


def test_pelny_wynik_liczy_roznice():
    k = _k(wynik_g=2, wynik_a=1)
    _oblicz_roznica_modeli([k])
    assert isinstance(k["roznica_modeli"], float)


def test_zero_goli_nie_staje_sie_jedynka():
    zero = _k(wynik_g=0, wynik_a=0)
    jeden = _k(wynik_g=1, wynik_a=1)
    _oblicz_roznica_modeli([zero, jeden])
    assert zero["roznica_modeli"] != jeden["roznica_modeli"]


def test_zbiorczy_log_licznika_pominietych(caplog):
    wyniki = [_k(wynik_g=None, wynik_a=None), _k(wynik_g=None, wynik_a=None),
              _k(wynik_g=1, wynik_a=0)]
    with caplog.at_level(logging.INFO, logger=daily_phases.log.name):
        _oblicz_roznica_modeli(wyniki)
    wpisy = [r for r in caplog.records if "brak wyniku" in r.getMessage()]
    assert len(wpisy) == 1
    assert "2" in wpisy[0].getMessage()


def test_konsument_decision_score_znosi_none_i_brak_klucza():
    """None/brak roznica_modeli nie wywala score_kandydat i nie jest karą."""
    for rozn in ({"roznica_modeli": None}, {}):
        score, powody = score_kandydat({"ev_netto": 0.1, "pewnosc": 0.7, **rozn})
        assert isinstance(score, int)
        assert any("ROZBIEŻNOŚĆ" in p for p in powody)
