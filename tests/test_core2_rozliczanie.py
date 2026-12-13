"""Poprawki po przeglądzie modułu core-2 (docs/gemini_review.md, G-core-2-1..6)."""
import json
import sqlite3
from contextlib import contextmanager
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

import footstats.core.backtest as bt
import footstats.core.bankroll as br
import footstats.core.clv_tracker as clv
import footstats.core.coupon_settlement as cs
import footstats.core.coupon_tracker as ct

_SCHEMAT = """
CREATE TABLE coupons (
    id INTEGER PRIMARY KEY AUTOINCREMENT, status TEXT, kupon_type TEXT,
    legs_json TEXT, total_odds REAL, stake_pln REAL, payout_pln REAL, roi_pct REAL,
    match_date_first TEXT, user_id INTEGER, settled_at TIMESTAMP, bookmaker TEXT);
CREATE TABLE bankroll_state (
    id INTEGER PRIMARY KEY AUTOINCREMENT, balance REAL, updated_at TEXT, user_id INTEGER UNIQUE);
CREATE TABLE bankroll_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT DEFAULT CURRENT_TIMESTAMP,
    change_pln REAL, new_balance REAL, type TEXT, description TEXT, user_id INTEGER);
INSERT INTO bankroll_state (balance, user_id) VALUES (90.0, 7);
"""


def _dzien(ile_temu: int) -> str:
    return (date.today() - timedelta(days=ile_temu)).isoformat()


@pytest.fixture
def baza(tmp_path, monkeypatch):
    sciezka = tmp_path / "t.db"

    @contextmanager
    def polacz():
        conn = sqlite3.connect(sciezka)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    with polacz() as conn:
        conn.executescript(_SCHEMAT)
    for modul in (cs, bt, br):
        monkeypatch.setattr(modul, "_connect", polacz, raising=False)
    monkeypatch.setattr(bt, "init_db", lambda: None)
    monkeypatch.setattr(cs, "_find_leg_result", lambda *a, **k: None)
    return polacz


def _kupon(polacz, *nogi, typ="accumulator", pierwszy=30) -> int:
    with polacz() as conn:
        return conn.execute(
            "INSERT INTO coupons (status, kupon_type, legs_json, total_odds, stake_pln,"
            " match_date_first, user_id) VALUES ('ACTIVE', ?, ?, 2.0, 10.0, ?, 7)",
            (typ, json.dumps(list(nogi)), _dzien(pierwszy)),
        ).lastrowid


def _noga(home="PSG", **reszta) -> dict:
    return {"home": home, "away": "Lyon", "tip": "1", **reszta}


def _stan(polacz, kupon_id) -> tuple[str, float, list[str]]:
    with polacz() as conn:
        status = conn.execute("SELECT status FROM coupons WHERE id=?", (kupon_id,)).fetchone()[0]
        saldo = conn.execute("SELECT balance FROM bankroll_state WHERE user_id=7").fetchone()[0]
        wpisy = [r[0] for r in conn.execute("SELECT type FROM bankroll_history ORDER BY id")]
    return status, saldo, wpisy


def _rozlicz():
    return cs.settle_active_coupons(days_back=3, dry_run=False, verbose=False)


@pytest.mark.parametrize("typ", ["accumulator", "A"])
def test_void_oddaje_stawke_raz(baza, typ):
    kupon_id = _kupon(baza, _noga(), typ=typ)
    _rozlicz()
    _rozlicz()
    assert _stan(baza, kupon_id) == ("VOID", 100.0, ["REFUND"])


def test_void_kuponu_systemowego_nie_dopisuje_pieniedzy(baza):
    kupon_id = _kupon(baza, _noga(), typ="SINGLE")
    _rozlicz()
    assert _stan(baza, kupon_id) == ("VOID", 90.0, [])


def test_void_po_rownoleglym_rozliczeniu_nie_zwraca_stawki(baza, monkeypatch):
    kupon_id = _kupon(baza, _noga())

    def konkurent(*a, **k):
        with baza() as conn:
            conn.execute("UPDATE coupons SET status='LOST' WHERE id=?", (kupon_id,))

    monkeypatch.setattr(cs, "_find_leg_result", konkurent)
    _rozlicz()
    assert _stan(baza, kupon_id) == ("LOST", 90.0, [])


def test_kazda_noga_szukana_w_swoim_dniu(baza, monkeypatch):
    _kupon(baza, _noga(match_date=_dzien(5)), _noga("Lille", match_date=_dzien(2)), pierwszy=5)
    szukane = []
    monkeypatch.setattr(cs, "_find_leg_result",
                        lambda h, a, dzien, *r: szukane.append((h, dzien)) or "2-0")
    _rozlicz()
    assert szukane == [("PSG", _dzien(5)), ("Lille", _dzien(2))]


def test_kupon_nie_jest_anulowany_gdy_ostatni_mecz_swiezy(baza):
    kupon_id = _kupon(baza, _noga(match_date=_dzien(12)), _noga("Lille", match_date=_dzien(1)),
                      pierwszy=12)
    _rozlicz()
    assert _stan(baza, kupon_id)[0] == "ACTIVE"


def test_mecz_z_przyszlosci_nie_zuzywa_limitu_api(baza, monkeypatch):
    _kupon(baza, _noga(match_date=_dzien(1)), _noga("Lille", match_date=_dzien(-2)), pierwszy=1)
    szukane = []
    monkeypatch.setattr(cs, "_find_leg_result", lambda h, *a: szukane.append(h) or "2-0")
    _rozlicz()
    assert szukane == ["PSG"]


def test_czesciowy_zapis_nie_nadpisuje_rozliczonego_kuponu(baza, monkeypatch):
    kupon_id = _kupon(baza, _noga(), _noga("Lille"), pierwszy=1)

    def wynik(home, *a, **k):
        if home == "PSG":
            return "2-0"
        with baza() as conn:
            conn.execute("UPDATE coupons SET status='WON', legs_json='[]' WHERE id=?", (kupon_id,))
        return None

    monkeypatch.setattr(cs, "_find_leg_result", wynik)
    _rozlicz()
    with baza() as conn:
        assert conn.execute("SELECT legs_json FROM coupons").fetchone()[0] == "[]"


def test_saldo_zmieniane_jednym_polaczeniem(baza, monkeypatch):
    otwarte, najwiecej = 0, 0

    @contextmanager
    def licz():
        nonlocal otwarte, najwiecej
        otwarte += 1
        najwiecej = max(najwiecej, otwarte)
        try:
            with baza() as conn:
                yield conn
        finally:
            otwarte -= 1

    monkeypatch.setattr(br, "_connect", licz)
    assert br.update_bankroll(5.0, "WIN", user_id=7) == 95.0
    assert najwiecej == 1


def test_bet_nie_schodzi_ponizej_zera(baza):
    assert br.process_bet(500.0, user_id=7) == 0


@pytest.mark.parametrize("saldo,strata,oczekiwane", [(0.0, 0.0, False), (0.0, 5.0, True)])
def test_stop_loss_przy_pustym_saldzie(monkeypatch, saldo, strata, oczekiwane):
    monkeypatch.setattr(br, "get_current_bankroll", lambda uid=1: saldo)
    monkeypatch.setattr(br, "get_daily_loss", lambda uid=1: strata)
    assert br.check_daily_stop_loss(7) is oczekiwane


@pytest.mark.parametrize("modul,nazwa", [(ct, "init_coupon_tables"), (clv, "_ensure_clv_column")])
def test_ddl_raz_na_proces_ale_ponawiane_po_bledzie(monkeypatch, modul, nazwa):
    proby = []

    class Conn:
        def __enter__(self):
            proby.append(1)
            if len(proby) == 1:
                raise OSError("baza chwilowo niedostępna")
            return self

        def __exit__(self, *a):
            return False

        def __getattr__(self, _):
            return lambda *a, **k: SimpleNamespace(fetchone=lambda: None, fetchall=list)

    monkeypatch.setattr(modul, "_connect", Conn)
    funkcja = getattr(modul, nazwa)
    with pytest.raises(OSError):
        funkcja()
    funkcja()
    funkcja()
    assert len(proby) == 2


def test_blad_dodawania_kolumny_clv_nie_jest_zapamietany_jako_sukces(monkeypatch):
    proby = []

    class Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql, params=()):
            proby.append(sql)
            if len(proby) == 1:
                raise RuntimeError("lock timeout")

    monkeypatch.setattr(clv, "_connect", Conn)
    with pytest.raises(RuntimeError):
        clv._ensure_clv_column()
    clv._ensure_clv_column()
    assert len(proby) == 2
