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


def test_typowany_wynik_nie_udaje_poissona():
    """Od 24.12 liczą się tylko prawdziwe ramiona; wynik Bzzoiro nie zastępuje λ."""
    k = _k(wynik_g=2, wynik_a=1)
    _oblicz_roznica_modeli([k])
    assert "roznica_modeli" not in k


def test_zbiorczy_log_licznika_pominietych(caplog):
    pelny = _k(arm_poisson={"pw": 50.0, "pr": 30.0, "pp": 20.0},
               arm_rynek={"pw": 40.0, "pr": 30.0, "pp": 30.0})
    with caplog.at_level(logging.INFO, logger=daily_phases.log.name):
        _oblicz_roznica_modeli([_k(), _k(), pelny])
    wpisy = [r for r in caplog.records if "bez kompletu ramion" in r.getMessage()]
    assert len(wpisy) == 1
    assert "2 z 3" in wpisy[0].getMessage()


def test_konsument_decision_score_znosi_none_i_brak_klucza():
    """None/brak roznica_modeli nie wywala score_kandydat i nie jest karą."""
    for rozn in ({"roznica_modeli": None}, {}):
        score, powody = score_kandydat({"ev_netto": 0.1, "pewnosc": 0.7, **rozn})
        assert isinstance(score, int)
        assert any("ROZBIEŻNOŚĆ" in p for p in powody)
