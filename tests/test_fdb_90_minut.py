"""football-data.org: `fullTime` niesie dogrywke i karne, kupony rozliczamy po 90 min."""
from __future__ import annotations

import pytest

from footstats.core.coupon_settlement import _znajdz_wynik_fdb
from footstats.scrapers.football_data import APIClient

# Liczby z dokumentacji: docs.football-data.org/general/v4/overtime.html
_KARNE = {"duration": "PENALTY_SHOOTOUT", "fullTime": {"home": 7, "away": 6},
          "regularTime": {"home": 1, "away": 1}, "extraTime": {"home": 0, "away": 0},
          "penalties": {"home": 6, "away": 5}}


def _mecz(score: dict) -> dict:
    return {"homeTeam": {"name": "Arsenal"}, "awayTeam": {"name": "Porto"},
            "utcDate": "2026-03-10T20:00:00Z", "score": score}


@pytest.mark.parametrize("score,wynik", [
    (_KARNE, "1-1"),
    ({"duration": "EXTRA_TIME", "fullTime": {"home": 3, "away": 2},
      "regularTime": {"home": 2, "away": 2}}, "2-2"),
    ({"duration": "EXTRA_TIME", "fullTime": {"home": 3, "away": 2}}, None),
    ({"duration": "REGULAR", "fullTime": {"home": 3, "away": 0}}, "3-0"),
    ({"fullTime": {"home": 0, "away": 0}}, "0-0"),
])
def test_rozliczenie_po_90_minutach(score, wynik):
    assert _znajdz_wynik_fdb("Arsenal", "Porto", [_mecz(score)]) == wynik


def test_historia_druzyny_tez_po_90_minutach(monkeypatch):
    klient = APIClient.__new__(APIClient)
    monkeypatch.setattr(klient, "get", lambda *a, **k: {"matches": [_mecz(_KARNE)]})
    df = klient.wyniki("CL")
    assert (df.gole_g[0], df.gole_a[0]) == (1, 1)
