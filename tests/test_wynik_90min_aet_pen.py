"""AET/PEN: rozliczamy wynikiem po 90 minutach (score.fulltime), nie goals (120 min)."""
from __future__ import annotations

import json
from unittest.mock import patch

import pytest

import footstats.evening_agent as ea
from footstats.scrapers import results_updater as ru
from footstats.scrapers.sources import thesportsdb_source
from footstats.scrapers.sources.af_source import APIFootballSource
from footstats.scrapers.sources.thesportsdb_source import TheSportsDBSource


def _fix(status: str, goals=(2, 1), fulltime=(1, 1)) -> dict:
    score: dict = {}
    if fulltime is not None:
        score["fulltime"] = {"home": fulltime[0], "away": fulltime[1]}
    return {
        "fixture": {"id": 1, "status": {"short": status}},
        "teams": {"home": {"name": "Legia"}, "away": {"name": "Lech"}},
        "goals": {"home": goals[0], "away": goals[1]},
        "score": score,
    }


@pytest.mark.parametrize("status", ["AET", "PEN"])
def test_results_updater_uzywa_wyniku_90min(status):
    assert ru._fixture_to_result(_fix(status))[2] == "1-1"


@pytest.mark.parametrize("status", ["AET", "PEN"])
def test_results_updater_brak_fulltime_to_none(status):
    assert ru._fixture_to_result(_fix(status, fulltime=None)) is None
    assert ru._fixture_to_result(_fix(status, fulltime=(None, None))) is None


def test_results_updater_ft_bez_zmian():
    assert ru._fixture_to_result(_fix("FT", fulltime=None))[2] == "2-1"


@pytest.mark.parametrize("status", ["AET", "PEN"])
def test_evening_agent_uzywa_wyniku_90min(status):
    assert ea._wynik_z_fixture(_fix(status)) == ("Legia", "Lech", "1-1")


@pytest.mark.parametrize("status", ["AET", "PEN"])
def test_evening_agent_brak_fulltime_to_none(status):
    assert ea._wynik_z_fixture(_fix(status, fulltime=None)) is None


def test_evening_agent_ft_bez_zmian():
    assert ea._wynik_z_fixture(_fix("FT", fulltime=None)) == ("Legia", "Lech", "2-1")


@pytest.mark.parametrize("status", ["AET", "PEN"])
def test_af_source_uzywa_wyniku_90min(status):
    m = APIFootballSource()._mapuj_fixture(_fix(status), "2026-06-24")
    assert (m.ft_home, m.ft_away) == (1, 1)


@pytest.mark.parametrize("status", ["AET", "PEN"])
def test_af_source_brak_fulltime_to_brak_wyniku(status):
    m = APIFootballSource()._mapuj_fixture(_fix(status, fulltime=None), "2026-06-24")
    assert m.ft_home is None and m.ft_away is None
    assert m.to_result_str() is None


def test_af_source_ft_bez_zmian():
    m = APIFootballSource()._mapuj_fixture(_fix("FT", fulltime=None), "2026-06-24")
    assert (m.ft_home, m.ft_away) == (2, 1)


@pytest.mark.parametrize("status", ["AET", "PEN", "AP", "After Extra Time", "After Penalties"])
def test_thesportsdb_dogrywka_karne_nierozliczalne(status):
    m = TheSportsDBSource(api_key="3")._mapuj_event(
        {"strHomeTeam": "A", "strAwayTeam": "B", "intHomeScore": "2",
         "intAwayScore": "1", "strStatus": status}, "2026-06-24")
    assert m.ft_home is None and m.ft_away is None
    assert m.to_result_str() is None


def test_thesportsdb_ft_bez_zmian():
    m = TheSportsDBSource(api_key="3")._mapuj_event(
        {"strHomeTeam": "A", "strAwayTeam": "B", "intHomeScore": "2",
         "intAwayScore": "1", "strStatus": "FT"}, "2026-06-24")
    assert (m.ft_home, m.ft_away) == (2, 1)
