"""`model_log` loguje OBA ramiona ensemble (Poisson i rynek) + efektywna wage rynku.

PO CO: `ENSEMBLE_MARKET_WEIGHT` mozna dobrac tylko na zywych danych, a w
`model_log` laduje juz WYNIK blendu — z niego nie da sie przeliczyc blendu dla
innej wagi. Zapisujemy wiec oba wejscia, zeby po rozliczeniu liczyc
kontrfaktyczne NLL dla dowolnego w. Predykcje (pw/pr/pp/o25/bt) NIE moga sie zmienic.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from footstats.core.ensemble import effective_market_weight, ensemble_probs
from footstats.core.quick_picks import szybkie_pewniaczki_2dni

_SOON = datetime.now() + timedelta(hours=6)
_EVENT = {
    "gosp": "Arsenal", "gosc": "Chelsea", "liga": "Premier League",
    "data": _SOON.strftime("%Y-%m-%d"), "godzina": _SOON.strftime("%H:%M"),
    "pred_ml": {"percent": {"home": "60%", "draw": "20%", "away": "20%"},
                "btts": "50%", "over_2_5": "55%"},
    "odds": {"home": 1.8, "draw": 3.5, "away": 4.0},
}
_POISSON_PRED = {
    "lambda_g": 1.62, "lambda_a": 1.08,
    "p_wygrana": 50.0, "p_remis": 30.0, "p_przegrana": 20.0,
    "btts": 40.0, "over25": 45.0, "under25": 55.0,
}
_DF = pd.DataFrame([{"gospodarz": "A", "goscie": "B", "gole_g": 1, "gole_a": 0,
                     "data": "2026-01-01"}])


def _uruchom(monkeypatch, waga: str | None = None) -> dict:
    if waga is None:
        monkeypatch.delenv("ENSEMBLE_MARKET_WEIGHT", raising=False)
    else:
        monkeypatch.setenv("ENSEMBLE_MARKET_WEIGHT", waga)
    klient = MagicMock()
    klient._valid = True
    klient.predykcje_tygodnia.return_value = [_EVENT]
    mock = MagicMock()
    mock.analiza.return_value = None
    mock_klas = MagicMock()
    mock_klas.klasyfikuj.return_value = None
    with patch("footstats.core.poisson.predict_match", return_value=_POISSON_PRED), \
            patch("footstats.core.fortress.HomeFortress", return_value=mock), \
            patch("footstats.core.h2h.AnalizaH2H", return_value=mock), \
            patch("footstats.core.fatigue.HeurystaZmeczeniaRotacji", return_value=mock), \
            patch("footstats.core.classifier.KlasyfikatorMeczu", return_value=mock_klas):
        wyniki = szybkie_pewniaczki_2dni(klient, prog=0.0, df_mecze=_DF)
    assert wyniki
    return wyniki[0]


# ── (a) kandydat niesie ramiona, predykcje bez zmian ────────────────────────

def test_kandydat_niesie_oba_ramiona_i_wage(monkeypatch):
    r = _uruchom(monkeypatch)
    assert r["arm_poisson"] == {"pw": 50.0, "pr": 30.0, "pp": 20.0, "bt": 40.0, "o25": 45.0}
    assert r["arm_rynek"] == {"pw": 60.0, "pr": 20.0, "pp": 20.0, "bt": 50.0, "o25": 55.0}
    assert r["ensemble_w_rynek"] == pytest.approx(0.30)


def test_predykcje_niezmienione_wzgledem_ensemble(monkeypatch):
    r = _uruchom(monkeypatch)
    fin = ensemble_probs(r["arm_poisson"], r["arm_rynek"])
    for k in ("pw", "pr", "pp", "bt", "o25"):
        assert r[k] == round(fin[k], 1)
    # 0.7*50 + 0.3*60 = 53 — te same liczby co przed zmiana
    assert (r["pw"], r["pr"], r["pp"]) == (53.0, 27.0, 20.0)


def test_waga_z_env_trafia_do_kandydata(monkeypatch):
    r = _uruchom(monkeypatch, "0.7")
    assert r["ensemble_w_rynek"] == pytest.approx(0.7)
    assert r["pw"] == pytest.approx(0.3 * 50 + 0.7 * 60, abs=0.1)


def test_bez_ramienia_ml_arm_rynek_None(monkeypatch):
    monkeypatch.delenv("ENSEMBLE_MARKET_WEIGHT", raising=False)
    event = {k: v for k, v in _EVENT.items() if k != "pred_ml"}
    event["status"] = "notstarted"
    klient = MagicMock()
    klient._valid = True
    klient.predykcje_tygodnia.return_value = [event]
    mock = MagicMock()
    mock.analiza.return_value = None
    mock_klas = MagicMock()
    mock_klas.klasyfikuj.return_value = None
    with patch("footstats.core.poisson.predict_match", return_value=_POISSON_PRED), \
            patch("footstats.core.fortress.HomeFortress", return_value=mock), \
            patch("footstats.core.h2h.AnalizaH2H", return_value=mock), \
            patch("footstats.core.fatigue.HeurystaZmeczeniaRotacji", return_value=mock), \
            patch("footstats.core.classifier.KlasyfikatorMeczu", return_value=mock_klas):
        r = szybkie_pewniaczki_2dni(klient, prog=0.0, df_mecze=_DF)[0]
    assert r["arm_poisson"]["pw"] == 50.0
    assert r["arm_rynek"] is None
    assert r["ensemble_w_rynek"] is None


def test_effective_market_weight_default_i_env(monkeypatch):
    monkeypatch.delenv("ENSEMBLE_MARKET_WEIGHT", raising=False)
    assert effective_market_weight() == pytest.approx(0.30)
    monkeypatch.setenv("ENSEMBLE_MARKET_WEIGHT", "0.5")
    assert effective_market_weight("Premier League") == pytest.approx(0.5)


# ── (b) writer utrwala ramiona ──────────────────────────────────────────────

def _zapisz(monkeypatch, kandydat: dict) -> dict:
    from footstats.core import kalibracja_log as kl

    zapisane: dict = {}

    class _Conn:
        def execute(self, sql, params=()):
            wstawia = "INSERT INTO model_log" in sql
            if wstawia:
                zapisane["sql"] = " ".join(sql.split())
                zapisane["params"] = params

            class _R:
                @staticmethod
                def fetchone():
                    return {"id": 1} if wstawia else None
            return _R()

        def executescript(self, _s): pass
        def __enter__(self): return self
        def __exit__(self, *_): return False

    monkeypatch.setattr(kl, "_connect", lambda: _Conn())
    kl.zapisz_ocene({"data": "2026-09-10", "gospodarz": "Como", "goscie": "RB Leipzig",
                     "pw": 51.3, "pr": 23.3, "pp": 25.4, **kandydat})
    kolumny = zapisane["sql"].split("(", 1)[1].split(")", 1)[0]
    nazwy = [k.strip() for k in kolumny.split(",")]
    return dict(zip(nazwy, zapisane["params"], strict=True))


def test_writer_zapisuje_ramiona(monkeypatch):
    w = _zapisz(monkeypatch, {
        "arm_poisson": {"pw": 50.0, "pr": 30.0, "pp": 20.0, "bt": 40.0, "o25": 45.0},
        "arm_rynek": {"pw": 60.0, "pr": 20.0, "pp": 20.0, "bt": 50.0, "o25": 55.0},
        "ensemble_w_rynek": 0.3,
    })
    assert (w["p_pois_home"], w["p_pois_draw"], w["p_pois_away"]) == (50.0, 30.0, 20.0)
    assert (w["p_pois_bt"], w["p_pois_o25"]) == (40.0, 45.0)
    assert (w["p_rynek_home"], w["p_rynek_draw"], w["p_rynek_away"]) == (60.0, 20.0, 20.0)
    assert (w["p_rynek_bt"], w["p_rynek_o25"]) == (50.0, 55.0)
    assert w["ensemble_w_rynek"] == 0.3


def test_writer_brak_ramion_to_NULL(monkeypatch):
    w = _zapisz(monkeypatch, {})
    for kol in ("p_pois_home", "p_pois_draw", "p_pois_away", "p_pois_bt", "p_pois_o25",
                "p_rynek_home", "p_rynek_draw", "p_rynek_away", "p_rynek_bt",
                "p_rynek_o25", "ensemble_w_rynek"):
        assert w[kol] is None, kol


def test_writer_czesciowe_ramie_brakujacy_klucz_NULL(monkeypatch):
    w = _zapisz(monkeypatch, {"arm_poisson": {"pw": 50.0}, "arm_rynek": None})
    assert w["p_pois_home"] == 50.0
    assert w["p_pois_draw"] is None
    assert w["p_rynek_home"] is None


# ── (c) migracja idempotentna ───────────────────────────────────────────────

def test_init_dodaje_kolumny_ramion_idempotentnie(monkeypatch):
    from footstats.core import kalibracja_log as kl

    wykonane: list[str] = []

    class _Conn:
        def execute(self, sql, params=()):
            wykonane.append(" ".join(sql.split()))

        def executescript(self, s):
            wykonane.append(" ".join(s.split()))

        def __enter__(self): return self
        def __exit__(self, *_): return False

    monkeypatch.setattr(kl, "_connect", lambda: _Conn())
    kl.init_kalibracja_log()
    kl.init_kalibracja_log()  # raz na proces: ALTER blokuje tabele
    for kol in ("p_pois_home", "p_rynek_o25", "ensemble_w_rynek"):
        alter = f"ALTER TABLE model_log ADD COLUMN IF NOT EXISTS {kol} REAL"
        assert wykonane.count(alter) == 1, kol
