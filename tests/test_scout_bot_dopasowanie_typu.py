"""_scout_bot_ocen: kurs dobierany po kodzie typu, nie po podciagu opisu."""
import pytest

from footstats.core.quick_picks import _scout_bot_ocen

ODDS = {"home": 2.0, "draw": 3.3, "away": 4.0, "btts": 1.8,
        "over_2_5": 1.9, "under_2_5": 2.1}


@pytest.mark.parametrize("opis,kurs", [
    ("1 – Wygrana Bayern", 2.0),
    ("2 – Wygrana 1. FC Köln", 4.0),
    ("1X – Gosp. lub Remis", None),
    ("X2 – Remis lub Gosc", None),
    ("12 – Ktos wygrywa", None),
    ("BTTS TAK", 1.8),
    ("Over 2.5", 1.9),
    ("Under 2.5", 2.1),
])
def test_kurs_wedlug_kodu_typu(opis, kurs):
    wynik = _scout_bot_ocen(
        [(opis, 60.0)], ODDS, 50.0, 25.0, 25.0, 55.0, 58.0, 42.0,
    )
    assert wynik["oceny"][0]["kurs"] == kurs
