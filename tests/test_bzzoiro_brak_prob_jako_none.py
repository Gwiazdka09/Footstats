"""Brak prob_over_25 / prob_btts_yes u Bzzoiro to BRAK (None), nie 0.0.

0.0 trafialo do ensemble z wagą 0.70 po stronie Poissona i rozcieńczało
sygnał o 30%, wyglądając przy tym jak prawdziwe "0% na Over 2.5".
"""
from footstats.core.ensemble import ensemble_probs
from footstats.scrapers.bzzoiro import _bzz_parse_prob


def test_brak_over25_i_btts_to_none():
    wyp = _bzz_parse_prob(
        {"prob_home_win": 50.0, "prob_draw": 30.0, "prob_away_win": 20.0})
    assert wyp is not None
    pw, pr, pp, bt, o25 = wyp
    assert (pw, pr, pp) == (50.0, 30.0, 20.0)
    assert bt is None and o25 is None


def test_brak_tylko_over25_btts_zostaje():
    wyp = _bzz_parse_prob({"prob_home_win": 0.5, "prob_draw": 0.3,
                           "prob_away_win": 0.2, "prob_btts_yes": 0.6})
    assert wyp[3] == 60.0 and wyp[4] is None


def test_komplet_bez_zmian_i_zero_to_prawdziwe_zero():
    wyp = _bzz_parse_prob({"prob_home_win": 50, "prob_draw": 30,
                           "prob_away_win": 20, "prob_btts_yes": 55,
                           "prob_over_25": 0})
    assert wyp[3] == 55.0 and wyp[4] == 0.0


def test_format_percent_bez_totali_to_none():
    wyp = _bzz_parse_prob({"percent": {"home": "50%", "draw": "30%", "away": "20%"}})
    assert wyp[3] is None and wyp[4] is None


def test_ensemble_none_w_ramieniu_bzz_bierze_wartosc_poissona():
    p_pois = {"pw": 50.0, "pr": 30.0, "pp": 20.0, "bt": 48.0, "o25": 55.0}
    p_bzz = {"pw": 40.0, "pr": 30.0, "pp": 30.0, "bt": None, "o25": None}
    out = ensemble_probs(p_pois, p_bzz, wagi={"poisson": 0.7, "bzzoiro": 0.3})
    assert out["o25"] == 55.0 and out["bt"] == 48.0
    assert abs(out["pw"] - (50 * 0.7 + 40 * 0.3)) < 1e-9


def test_ensemble_none_w_ramieniu_poissona_bierze_bzz():
    out = ensemble_probs({"o25": None}, {"o25": 62.0})
    assert out["o25"] == 62.0


def test_ensemble_normalny_przypadek_bez_zmian():
    out = ensemble_probs({"o25": 50.0}, {"o25": 70.0},
                         wagi={"poisson": 0.7, "bzzoiro": 0.3})
    assert abs(out["o25"] - 56.0) < 1e-9
