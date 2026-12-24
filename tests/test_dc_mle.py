"""Testy czystego estymatora Dixon-Coles MLE (core/dc_mle.py)."""
import numpy as np
import pandas as pd
import pytest

from footstats.core import dc_mle


def _liga(n_kolejek: int = 6, seed: int = 0) -> pd.DataFrame:
    """Syntetyczna liga: 'Mocni' strzelaja duzo, 'Slabi' malo."""
    rng = np.random.default_rng(seed)
    sily = {"Mocni": 2.2, "Sredni1": 1.3, "Sredni2": 1.3, "Slabi": 0.6}
    druzyny = list(sily)
    wiersze = []
    dzien = pd.Timestamp("2025-01-01")
    for _ in range(n_kolejek * 5):
        for g in druzyny:
            for a in druzyny:
                if g == a:
                    continue
                wiersze.append({
                    "date": dzien, "home": g, "away": a,
                    "hg": rng.poisson(sily[g] / sily[a] ** 0.5 * 1.1),
                    "ag": rng.poisson(sily[a] / sily[g] ** 0.5),
                })
        dzien += pd.Timedelta(days=7)
    return pd.DataFrame(wiersze)


def test_za_malo_meczow_zwraca_none():
    df = _liga().head(10)
    assert dc_mle.dopasuj_lige(df, pd.Timestamp("2030-01-01")) is None


def test_nie_widzi_meczow_od_cutoff():
    df = _liga()
    cutoff = df["date"].iloc[len(df) // 2]
    par = dc_mle.dopasuj_lige(df, cutoff)
    assert par is not None
    assert par.n_meczow == int((df["date"] < cutoff).sum())


def test_prawdopodobienstwa_spojne():
    par = dc_mle.dopasuj_lige(_liga(), pd.Timestamp("2030-01-01"))
    p = dc_mle.przewiduj(par, "Mocni", "Slabi")
    assert p["p_home"] + p["p_draw"] + p["p_away"] == pytest.approx(1.0, abs=1e-9)
    assert p["over05"] > p["over15"] > p["over25"] > p["over35"] > p["over45"]
    assert 0 < p["btts"] < 1


def test_mocniejszy_faworytem():
    par = dc_mle.dopasuj_lige(_liga(), pd.Timestamp("2030-01-01"))
    p = dc_mle.przewiduj(par, "Mocni", "Slabi")
    odwrot = dc_mle.przewiduj(par, "Slabi", "Mocni")
    assert p["p_home"] > p["p_away"]
    assert p["lambda_h"] > odwrot["lambda_h"]


def test_nieznana_druzyna_none():
    par = dc_mle.dopasuj_lige(_liga(), pd.Timestamp("2030-01-01"))
    assert dc_mle.przewiduj(par, "Mocni", "Nieznani FC") is None


def test_btts_z_macierzy_z_tau():
    """BTTS liczony z macierzy PO korekcie tau (nie z niezaleznych Poissonow)."""
    m = dc_mle.macierz(1.4, 1.1, rho=-0.1)
    m0 = dc_mle.macierz(1.4, 1.1, rho=0.0)
    assert m.sum() == pytest.approx(1.0)
    assert m[1:, 1:].sum() != pytest.approx(m0[1:, 1:].sum(), abs=1e-4)


# ── Ramie cienia na ramce produkcyjnej ──────────────────────────────────────

def _ramka_prod() -> pd.DataFrame:
    df = _liga().rename(columns={"home": "gospodarz", "away": "goscie",
                                 "hg": "gole_g", "ag": "gole_a", "date": "data"})
    return df.assign(league="TST-Liga")


def test_ramie_cienia_zgodne_z_bezposrednim_dopasowaniem():
    df = _ramka_prod()
    p = dc_mle.ramie_cienia("Mocni", "Slabi", df)
    cutoff = df["data"].max() + pd.Timedelta(days=1)
    oczekiwane = dc_mle.przewiduj(dc_mle.dopasuj_lige(_liga(), cutoff), "Mocni", "Slabi")
    assert p["pw"] == pytest.approx(100 * oczekiwane["p_home"])
    assert p["pw"] + p["pr"] + p["pp"] == pytest.approx(100.0)
    assert p["o25"] == pytest.approx(100 * oczekiwane["over25"])


def test_ramie_cienia_dopasowuje_lige_raz(monkeypatch):
    df = _ramka_prod()
    wolania = []
    prawdziwa = dc_mle.dopasuj_lige
    monkeypatch.setattr(dc_mle, "dopasuj_lige",
                        lambda *a, **k: wolania.append(1) or prawdziwa(*a, **k))
    dc_mle.ramie_cienia("Mocni", "Slabi", df)
    dc_mle.ramie_cienia("Sredni1", "Sredni2", df)
    assert len(wolania) == 1


def test_ramie_cienia_none_dla_dwoch_lig_i_braku_historii():
    df = _ramka_prod()
    inna = df.assign(league="TST-Inna", gospodarz="X " + df["gospodarz"],
                     goscie="X " + df["goscie"])
    razem = pd.concat([df, inna], ignore_index=True)
    assert dc_mle.ramie_cienia("Mocni", "X Slabi", razem) is None
    assert dc_mle.ramie_cienia("Mocni", "Nieznani FC", razem) is None
    assert dc_mle.ramie_cienia("Mocni", "Slabi", df.drop(columns="league")) is None
