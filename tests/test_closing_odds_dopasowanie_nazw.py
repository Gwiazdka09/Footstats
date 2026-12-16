"""closing_odds._pasuje: nazwy z football-data (skroty) vs nasze nazwy."""
from __future__ import annotations

import pytest

from footstats.scrapers.closing_odds import _pasuje

# (nasza nazwa, nazwa ze zrodla kursow)
_POZYTYWNE = [
    ("Manchester United", "Man United"),
    ("Manchester City", "Man City"),
    ("Atletico Madrid", "Ath Madrid"),
    ("FC Barcelona", "Barcelona"),
    ("Bayer Leverkusen", "Leverkusen"),
    ("Borussia Dortmund", "Dortmund"),
    ("Eintracht Frankfurt", "Ein Frankfurt"),
    ("Nottingham Forest", "Nott'm Forest"),
    ("AC Milan", "Milan"),
    ("AS Roma", "Roma"),
    ("Wolverhampton Wanderers", "Wolves"),
]
_NEGATYWNE = [
    ("Manchester United", "Man City"),
    ("AC Milan", "Inter"),
    ("Real Madrid", "Ath Madrid"),
    ("Roma", "Lazio"),
]


@pytest.mark.parametrize("nasza,zrodlo", _POZYTYWNE)
def test_skrot_ze_zrodla_kursow_pasuje(nasza, zrodlo):
    assert _pasuje(zrodlo, nasza)


@pytest.mark.parametrize("nasza,zrodlo", _NEGATYWNE)
def test_inny_klub_nie_pasuje(nasza, zrodlo):
    assert not _pasuje(zrodlo, nasza)


@pytest.mark.parametrize("a,b", [("", "Roma"), ("Roma", "")])
def test_pusta_nazwa_nie_pasuje(a, b):
    assert not _pasuje(a, b)
