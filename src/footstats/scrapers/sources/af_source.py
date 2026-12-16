"""
af_source.py — adapter API-Football jako pierwsze źródło ResultsSource.

Reużywa istniejącego klienta APIFootball (cache + budżet) — fetch() woła
/fixtures raz na dzień (cache'owane przez mechanizm AF), nigdy nie rzuca.
"""
from __future__ import annotations

import logging

from footstats.scrapers.api_football import APIFootball
from footstats.scrapers.sources.base import MatchData
from footstats.utils.betting import gole_90min_z_fixture
from footstats.utils.helpers import _s

log = logging.getLogger(__name__)

# Statusy API-Football oznaczające zakończony mecz (zgodnie z evening_agent._wynik_z_fixture)
_STATUSY_ZAKONCZONE = ("FT", "AET", "PEN")


class APIFootballSource:
    """Adapter API-Football do wspólnego interfejsu ResultsSource."""

    name: str = "api-football"

    def __init__(self, klient: APIFootball | None = None) -> None:
        if klient is None:
            from footstats.core.apisports_gate import klucz as _klucz_af

            klucz = _klucz_af()
            klient = APIFootball(klucz or "")
        self._klient = klient

    def _get(self, endpoint: str, params: dict | None = None) -> dict | None:
        """Pośredni wrapper na klienta — ułatwia mockowanie w testach."""
        return self._klient._get(endpoint, params or {})

    def fetch(self, date: str) -> list[MatchData]:
        """
        Pobiera mecze danego dnia z API-Football i mapuje na MatchData.
        Graceful: brak klucza/danych/błąd parsowania -> [].
        """
        from footstats.scrapers.results_updater import (
            AF_HORYZONT_DNI, data_w_zasiegu_af,
        )

        # Trzecie wejscie do tego samego API — i najlatwiejsze do przeoczenia,
        # bo agregator jest ostatnim fallbackiem w `_find_leg_result`. Bez tego
        # progu wdrozenie z 23.08 nie uciszylo produkcji: przebieg rozliczenia
        # dalej zbieral 19 odmow "Free plans do not have access", mimo ze dwa
        # wczesniejsze wejscia byly juz zabezpieczone.
        if not data_w_zasiegu_af(date[:10]):
            log.info("Data %s poza zasiegiem API-Football (prog %d dni) —"
                     " agregator pomija to zrodlo.", date[:10], AF_HORYZONT_DNI)
            return []

        try:
            dane = self._get("/fixtures", {"date": date[:10]})
            if not dane:
                return []
            mecze: list[MatchData] = []
            for fixture in dane.get("response", []):
                match = self._mapuj_fixture(fixture, date)
                if match is not None:
                    mecze.append(match)
            return mecze
        except (KeyError, TypeError, ValueError):
            return []

    def _mapuj_fixture(self, fixture: dict, date: str) -> MatchData | None:
        """Mapuje pojedynczy fixture API-Football na MatchData. None gdy brak drużyn."""
        teams = fixture.get("teams", {})
        home = _s(teams.get("home", {}).get("name", ""))
        away = _s(teams.get("away", {}).get("name", ""))
        if not home or not away:
            return None

        status_short = fixture.get("fixture", {}).get("status", {}).get("short", "")
        zakonczony = status_short in _STATUSY_ZAKONCZONE
        status = "finished" if zakonczony else (
            "scheduled" if status_short in ("NS", "TBD") else "unknown"
        )

        # AET/PEN: `goals` to wynik po dogrywce — bierzemy 90 minut (score.fulltime).
        gole = gole_90min_z_fixture(fixture) if zakonczony else None
        ft_home, ft_away = gole if gole is not None else (None, None)

        halftime = fixture.get("score", {}).get("halftime", {})
        ht_home, ht_away = halftime.get("home"), halftime.get("away")

        return MatchData(
            source=self.name,
            home=home,
            away=away,
            date=date[:10],
            status=status,
            ft_home=ft_home,
            ft_away=ft_away,
            ht_home=ht_home,
            ht_away=ht_away,
        )
