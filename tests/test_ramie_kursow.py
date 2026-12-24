"""Ramie rynku z kursow: odmarzowienie, flaga, dziennik (24.12.2026)."""
from __future__ import annotations

import pytest

from footstats.core.ensemble import prob_z_kursow
from tests.test_model_log_ramiona import _EVENT, _uruchom, _zapisz

_KURSY = {"home": 1.8, "draw": 3.5, "away": 4.0, "over_2_5": 1.9, "under_2_5": 1.9}


def test_odmarzowione_1x2_sumuje_sie_do_100_i_zachowuje_proporcje():
    p = prob_z_kursow(_KURSY)
    assert p["pw"] + p["pr"] + p["pp"] == pytest.approx(100.0)
    assert p["pw"] / p["pp"] == pytest.approx(4.0 / 1.8)
    assert p["o25"] == pytest.approx(50.0)


@pytest.mark.parametrize("zly", [None, 0, 1.0, "", "brak", float("nan"), float("inf")])
def test_niepelne_1x2_nie_daje_ramienia(zly):
    assert prob_z_kursow({**_KURSY, "draw": zly}) is None


def test_brak_under_daje_none_dla_goli_a_1x2_zostaje():
    p = prob_z_kursow({**_KURSY, "under_2_5": None})
    assert p["o25"] is None
    assert p["pw"] > 0


def test_brak_kursow_to_none():
    assert prob_z_kursow(None) is None
    assert prob_z_kursow({}) is None


def test_domyslnie_blend_bez_zmian_a_kursy_sa_w_kandydacie(monkeypatch):
    monkeypatch.delenv("ENSEMBLE_RAMIE_RYNKU", raising=False)
    r = _uruchom(monkeypatch)
    assert (r["pw"], r["pr"], r["pp"]) == (53.0, 27.0, 20.0)
    assert r["arm_kursy"]["pw"] == pytest.approx(prob_z_kursow(_EVENT["odds"])["pw"])


def test_flaga_podmienia_1x2_na_kursy_a_reszta_zostaje_z_ml(monkeypatch):
    monkeypatch.setenv("ENSEMBLE_RAMIE_RYNKU", "kursy")
    r = _uruchom(monkeypatch, "0.7")
    k = prob_z_kursow(_EVENT["odds"])
    assert r["pw"] == pytest.approx(0.3 * 50 + 0.7 * k["pw"], abs=0.06)
    assert r["pw"] + r["pr"] + r["pp"] == pytest.approx(100.0, abs=0.15)
    # Zdarzenie testowe nie ma kursow na gole: Over i BTTS dalej z ML Bzzoiro.
    assert r["o25"] == pytest.approx(0.3 * 45 + 0.7 * 55, abs=0.06)
    assert r["bt"] == pytest.approx(0.3 * 40 + 0.7 * 50, abs=0.06)
    # `p_rynek_*` nie zmienia znaczenia po wlaczeniu flagi.
    assert r["arm_rynek"]["pw"] == 60.0


def test_dziennik_zapisuje_kursy(monkeypatch):
    w = _zapisz(monkeypatch, {"arm_kursy": prob_z_kursow(_KURSY)})
    assert w["p_kursy_home"] == pytest.approx(51.0, abs=2.0)
    assert w["p_kursy_o25"] == pytest.approx(50.0)


def test_dziennik_bez_kursow_ma_null(monkeypatch):
    w = _zapisz(monkeypatch, {})
    assert all(w[f"p_kursy_{s}"] is None for s in ("home", "draw", "away", "o25"))


def test_awaria_cienia_nie_rusza_predykcji(monkeypatch):
    def _wybuch(*_a, **_k):
        raise ValueError("cien")
    monkeypatch.setattr("footstats.core.dc_mle.ramie_cienia", _wybuch)
    r = _uruchom(monkeypatch)
    assert r["arm_dcmle"] is None
    assert (r["pw"], r["pr"], r["pp"]) == (53.0, 27.0, 20.0)


def test_dziennik_zapisuje_cien(monkeypatch):
    w = _zapisz(monkeypatch, {"arm_dcmle": {"pw": 48.0, "pr": 27.0, "pp": 25.0,
                                            "bt": 52.0, "o25": 51.0}})
    assert (w["p_dcmle_home"], w["p_dcmle_bt"], w["p_dcmle_o25"]) == (48.0, 52.0, 51.0)


def test_procent_ponizej_jednego_nie_jest_ulamkiem():
    from footstats.scrapers.bzzoiro import _bzz_parse_prob
    pw, pr, pp, bt, o25 = _bzz_parse_prob({
        "prob_home_win": 94.5, "prob_draw": 4.8, "prob_away_win": 0.7,
        "prob_btts_yes": 0.9, "prob_over_25": 60.0})
    assert (pw, pr) == (94.5, 4.8)
    assert pp == pytest.approx(0.7)
    assert (bt, o25) == (0.9, 60.0)


def test_brak_rynku_goli_nie_daje_under_100(monkeypatch):
    from unittest.mock import MagicMock

    from footstats.core import quick_picks as qp
    zdarzenie = {**_EVENT, "pred_ml": {"prob_home_win": 60, "prob_draw": 20,
                                       "prob_away_win": 20}}
    klient = MagicMock()
    klient._valid = True
    klient.predykcje_tygodnia.return_value = [zdarzenie]
    monkeypatch.setenv("QUICK_PICKS_USE_POISSON_CACHE", "0")
    monkeypatch.setattr("footstats.data.historical_loader.load_cached", lambda: None)
    r = qp.szybkie_pewniaczki_2dni(klient, prog=40.0)[0]
    assert not [t for t, _ in r["typy"] if t.startswith("Under")]


def test_brak_o25_nie_jest_pewnym_underem_w_filtrze_value():
    from footstats.core.value_bet import filter_value_bets
    kandydat = {"pw": 40.0, "pr": 30.0, "pp": 30.0, "o25": 0.0, "bt": 0.0,
                "odds": {"home": 2.0, "draw": 3.0, "away": 3.0, "under_2_5": 1.9}}
    assert filter_value_bets([kandydat]) == []
