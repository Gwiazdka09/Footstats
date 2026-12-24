# -*- coding: utf-8 -*-
"""Regresje dla przegladu Gemini modulu cli/dashboard/operator (21.12.2026).

Kazdy test nazwany od znaleziska `G-cli-<nr>` z docs/gemini_review.md.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pandas as pd
import pytest

import footstats.operator.workflow as wf
from footstats import cli as cli_mod
from footstats import dashboard_dane as dd
from footstats.cli_commands import prob_typu_ml
from footstats.data_fetcher import _generuj_tabele_z_wynikow, tabela_zerowa
from footstats.operator_agent import _kod_z_raportu


# ── G-cli-3: sciezka dashboard.py ───────────────────────────────────────────

def test_cli_dashboard_lezy_obok_cli():
    """CLI szukalo dashboard.py dwa katalogi wyzej (poza pakietem)."""
    zrodlo = Path(cli_mod.__file__).read_text(encoding="utf-8")
    assert 'Path(__file__).parent / "dashboard.py"' in zrodlo
    assert (Path(cli_mod.__file__).parent / "dashboard.py").exists()


# ── G-cli-4 i P-cli-3: P typu wpisanego przez człowieka ─────────────────────────────────────────────────────────────────────

_ML = (50.0, 30.0, 20.0, 55.0, 60.0)  # 1, X, 2, BTTS, Over 2.5


@pytest.mark.parametrize("typ, oczekiwane", [
    ("1", 50.0), ("x", 30.0), ("2", 20.0), ("1X", 80.0), ("X2", 50.0), ("12", 70.0),
    ("BTTS", 55.0), ("BTTS TAK", 55.0), ("BTTS NIE", 45.0),
    ("Over 2.5", 60.0), ("OVER2.5", 60.0), ("over 2,5", 60.0), ("Under 2.5", 40.0),
    ("Over 1.5", None), ("?", None),
    ("Over 2.5 kartki", None), ("Over 2.5 + BTTS", None), ("Over HT 0.5", None), ("Over", None),
])
def test_prob_typu_z_wpisu_czlowieka(typ, oczekiwane):
    assert prob_typu_ml(typ, _ML) == oczekiwane


@pytest.mark.parametrize("typ", ["BTTS", "BTTS NIE", "Over 2.5", "Under 2.5"])
def test_brak_rynku_u_bzzoiro_to_brak_a_nie_zero(typ):
    assert prob_typu_ml(typ, (50.0, 30.0, 20.0, None, None)) is None


# ── G-cli-8: tabela zastepcza ma kolumny prawdziwej ─────────────────────────

def test_tabela_zerowa_ma_kolumny_jak_generowana():
    wyniki = pd.DataFrame({"gospodarz": ["A"], "goscie": ["B"],
                           "gole_g": [1], "gole_a": [0]})
    wzor = _generuj_tabele_z_wynikow(wyniki)
    zerowa = tabela_zerowa(["A", "B"])
    assert list(zerowa.columns) == list(wzor.columns)
    assert zerowa["Poz."].tolist() == [1, 2]
    assert zerowa["M"].tolist() == [0, 0]


def test_tabela_zerowa_pusta_lista():
    assert tabela_zerowa([]).empty


# ── G-cli-11: kod wyjscia z raportu ─────────────────────────────────────────

def _raport(tmp_path, tresc) -> Path:
    p = tmp_path / "r.json"
    p.write_text(tresc if isinstance(tresc, str) else json.dumps(tresc),
                 encoding="utf-8")
    return p


def test_kod_raport_ok(tmp_path):
    assert _kod_z_raportu(_raport(tmp_path, {"summary": {"fail": 0}})) == 0


def test_kod_raport_z_bledami(tmp_path):
    assert _kod_z_raportu(_raport(tmp_path, {"summary": {"fail": 2}})) == 1


@pytest.mark.parametrize("tresc", ["{zly json", {"summary": None}, {}, "[]"])
def test_kod_nieczytelny_raport_nie_jest_cichy(tmp_path, tresc, caplog):
    """Wczesniej `except: pass` (bez sladu), a `summary: null` dawalo AttributeError."""
    with caplog.at_level("WARNING", logger="footstats.operator"):
        assert _kod_z_raportu(_raport(tmp_path, tresc)) == 0
    assert "Raport" in caplog.text


def test_kod_brak_pliku(tmp_path):
    assert _kod_z_raportu(tmp_path / "nie_ma.json") == 0


# ── G-cli-2: dry_run operatora ──────────────────────────────────────────────

@pytest.fixture
def operator_dry(tmp_path, monkeypatch):
    monkeypatch.setattr(wf, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(wf, "STATE_FILE", tmp_path / "state" / "latest.json")
    monkeypatch.setattr(wf, "LOG_FILE", tmp_path / "logs" / "operator.log")
    monkeypatch.setattr(wf, "resolve_admin_user_id", lambda: 42)
    return wf.OperatorWorkflow(dry_run=True)


def test_dry_run_nie_wysyla_telegrama(operator_dry, monkeypatch):
    import footstats.utils.telegram_notify as tn
    wyslane: list[str] = []
    monkeypatch.setattr(tn, "telegram_dostepny", lambda: True)
    monkeypatch.setattr(tn, "send_message", wyslane.append)
    operator_dry._notify("x")
    assert wyslane == []


def test_dry_run_nie_zapisuje_recenzji(operator_dry, monkeypatch):
    import footstats.core.coupon_tracker as ct
    zapisane: list = []
    monkeypatch.setattr(ct, "get_active_coupons", lambda user_id: [{"id": 1}])
    monkeypatch.setattr(wf, "review_coupons", lambda rows, max_legs: [
        {"coupon_id": 1, "legs_count": 2, "ai_review": "r", "ai_ok": True}])
    monkeypatch.setattr(wf, "append_review_to_coupon",
                        lambda *a: zapisane.append(a))
    wynik = operator_dry.run_review()
    assert len(wynik) == 1
    assert zapisane == []


def test_domyslnie_nie_dry(tmp_path, monkeypatch):
    monkeypatch.setattr(wf, "STATE_DIR", tmp_path / "s")
    monkeypatch.setattr(wf, "LOG_FILE", tmp_path / "l" / "x.log")
    monkeypatch.setattr(wf, "resolve_admin_user_id", lambda: 42)
    assert wf.OperatorWorkflow().dry_run is False


# ── G-cli-12: waliduj respektuje bramke ─────────────────────────────────────

def test_waliduj_wylaczone_nie_idzie_do_sieci(monkeypatch):
    import footstats.scrapers.api_football as af_mod
    monkeypatch.setenv("APISPORTS_ENABLED", "0")

    def _boom(*a, **k):
        raise AssertionError("waliduj poszlo do sieci mimo wylacznika")

    monkeypatch.setattr(af_mod.requests, "get", _boom)
    ok, msg = af_mod.APIFootball("klucz").waliduj()
    assert ok is False
    assert "wylaczony" in msg.lower()


# ── dashboard_dane (G-cli-5/6/7/9/10/13) ────────────────────────────────────

def test_wczytaj_wf_brak_pliku(tmp_path):
    assert dd.wczytaj_wf_results(tmp_path / "nie_ma.db", None).empty


def test_wczytaj_wf_brak_tabeli(tmp_path):
    p = tmp_path / "wf.db"
    sqlite3.connect(p).close()
    assert dd.wczytaj_wf_results(p, None).empty


def test_wczytaj_wf_filtr_ligi(tmp_path):
    p = tmp_path / "wf.db"
    con = sqlite3.connect(p)
    pd.DataFrame({"league": ["A", "B"], "match_date": ["2026-01-01", "2026-01-02"]}).to_sql("wf_results", con, index=False)
    con.close()
    df = dd.wczytaj_wf_results(p, "A")
    assert df["league"].tolist() == ["A"]


def test_do_roi_odrzuca_niezweryfikowane():
    df = pd.DataFrame({"odds": [2.0, None, 1.5], "odds_verified": [1, 1, 0]})
    assert len(dd.do_roi(df)) == 1


def test_do_roi_bez_kolumny_verified():
    df = pd.DataFrame({"odds": [2.0, None]})
    assert len(dd.do_roi(df)) == 1


def test_krzywa_bankrolla_roi_narastajace():
    df = pd.DataFrame({
        "match_date": ["2026-01-02", "2026-01-01"],
        "tip_correct": [0, 1],
        "odds": [3.0, 2.0],
    })
    wynik = dd.krzywa_bankrolla(df, stawka=10.0, start=100.0)
    assert wynik["bankroll"].tolist() == pytest.approx([110.0, 100.0])
    assert wynik["roi_cum"].tolist() == pytest.approx([100.0, 0.0])


def test_od_kiedy_pauza_brak_daty():
    assert dd.od_kiedy_pauza({"paused_at": None}) == "?"
    assert dd.od_kiedy_pauza({"paused_at": "2026-12-21T01:02:03"}) == "2026-12-21T01:02"


def test_dashboard_tylko_na_loopback():
    """Dashboard bez logowania (pauza agenta) nie moze sluchac na 0.0.0.0."""
    import tomllib
    zrodlo = Path(cli_mod.__file__).read_text(encoding="utf-8")
    assert '"--server.address", "127.0.0.1"' in zrodlo
    cfg = Path(cli_mod.__file__).parents[2] / ".streamlit" / "config.toml"
    assert tomllib.loads(cfg.read_text(encoding="utf-8"))["server"]["address"] == "127.0.0.1"
