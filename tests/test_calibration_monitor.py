"""Monitor kalibracji: werdykt o progu 65 i zakres kuponów Systemu."""
import sqlite3

import pytest

from scripts import calibration_monitor as cm


@pytest.fixture
def baza(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE users (id INTEGER, username TEXT);
        CREATE TABLE predictions (ai_confidence INTEGER, tip_correct INTEGER, ai_tip TEXT, league TEXT);
        CREATE TABLE coupons (user_id INTEGER, kupon_type TEXT, status TEXT,
                              total_odds REAL, stake_pln REAL, payout_pln REAL);
        INSERT INTO users VALUES (2, 'System');
    """)
    monkeypatch.setattr(cm, "connect", lambda: conn)
    return conn


def _typy(conn, pewnosc, trafione, n):
    conn.executemany("INSERT INTO predictions (ai_confidence, tip_correct) VALUES (?,?)",
                     [(pewnosc, int(i < trafione)) for i in range(n)])


def test_werdykt_o_progu_65_widzi_typy_65_69(baza, capsys):
    """Liczby z prod 24.12: samo 70+ udaje przewagę, całe 65+ jest gorsze od ogółu."""
    _typy(baza, 55, 133, 259)
    _typy(baza, 62, 42, 55)
    _typy(baza, 67, 33, 67)
    _typy(baza, 75, 38, 63)

    cm.raport_kalibracji()

    out = capsys.readouterr().out
    assert "FLIP TERAZ" not in out
    assert "n=130" in out


def test_kupony_wielonogowe_nie_wchodza_do_wyniku_single(baza, capsys):
    baza.executemany("INSERT INTO coupons VALUES (2,?,?,2.0,2.0,0)",
                     [("SINGLE", "WON"), ("risk_high", "LOST")])

    cm.raport_system_paper()

    assert "(1/1)" in capsys.readouterr().out
