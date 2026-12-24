"""Testy resolve_admin_user_id."""
import os

import pytest

os.environ.setdefault("JWT_SECRET", "testsecret1234567890abcdef12345678")
os.environ.setdefault("OPERATOR_ADMIN_USERNAME", "admin")

from footstats.utils.admin_user import (
    BrakKontaAdmina,
    clear_admin_user_cache,
    get_operator_admin_username,
    resolve_admin_user_id,
)


@pytest.fixture(autouse=True)
def _clear_cache():
    clear_admin_user_cache()
    yield
    clear_admin_user_cache()


def test_get_operator_admin_username():
    assert get_operator_admin_username() == "admin"


def _baza(monkeypatch, wiersze):
    import sqlite3

    import footstats.utils.db as db

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE users (id INTEGER, username TEXT, is_active BOOL, is_admin BOOL)")
    conn.executemany("INSERT INTO users VALUES (?,?,?,?)", wiersze)
    monkeypatch.setattr(db, "connect", lambda: conn)


def test_zwraca_aktywne_konto_admina(monkeypatch):
    _baza(monkeypatch, [(7, get_operator_admin_username(), True, True)])
    assert resolve_admin_user_id() == 7


@pytest.mark.parametrize("aktywne, admin", [(False, True), (True, False)])
def test_konto_wylaczone_lub_bez_praw_nie_jest_operatorem(monkeypatch, aktywne, admin):
    _baza(monkeypatch, [(7, get_operator_admin_username(), aktywne, admin)])
    with pytest.raises(BrakKontaAdmina):
        resolve_admin_user_id()


def test_awaria_bazy_zatrzymuje_zamiast_zgadywac_konto_1(monkeypatch):
    """Decyzja właściciela 24.12.2026 — odwraca fallback z lipca (Neon quota-block)."""
    import psycopg2

    import footstats.utils.db as db

    def _boom(*_a, **_k):
        raise psycopg2.OperationalError("connection failed")

    monkeypatch.setattr(db, "connect", _boom)
    with pytest.raises(BrakKontaAdmina):
        resolve_admin_user_id()


def test_daily_agent_bez_konta_konczy_kodem_1_i_alarmuje(monkeypatch):
    import footstats.daily_agent as da

    def _brak():
        raise BrakKontaAdmina("baza lezy")

    alarmy = []
    monkeypatch.setattr("footstats.utils.admin_user.resolve_admin_user_id", _brak)
    monkeypatch.setattr(da, "_zbierz_migawke_kursow", lambda **_k: None)
    monkeypatch.setattr(da, "_wyslij_alarm", lambda *a, **_k: alarmy.append(a))
    monkeypatch.setattr("sys.argv", ["daily_agent", "--faza", "final"])

    with pytest.raises(SystemExit) as e:
        da.main()

    assert e.value.code == 1
    assert alarmy and "baza lezy" in alarmy[0][-1]


def test_blad_db_nie_jest_cache_owany():
    """G-du-7: błąd DB nie może zostać zapamiętany na stałe."""
    from unittest.mock import MagicMock, patch

    import psycopg2

    from footstats.utils.admin_user import (
        clear_admin_user_cache,
        clear_system_user_cache,
        resolve_admin_user_id,
        resolve_system_user_id,
    )

    clear_admin_user_cache()
    clear_system_user_cache()
    ok = MagicMock()
    ok.__enter__.return_value.execute.return_value.fetchone.return_value = {"id": 42}
    with patch("footstats.utils.db.connect",
               side_effect=[psycopg2.OperationalError("padla"), ok, ok]):
        with pytest.raises(BrakKontaAdmina):
            resolve_admin_user_id()
        assert resolve_admin_user_id() == 42      # kolejna próba trafia do DB
        assert resolve_admin_user_id() == 42      # sukces jest już w cache
    clear_admin_user_cache()
    clear_system_user_cache()
    with patch("footstats.utils.db.connect",
               side_effect=[psycopg2.OperationalError("padla"), ok]):
        assert resolve_system_user_id() is None
        assert resolve_system_user_id() == 42
    clear_admin_user_cache()
    clear_system_user_cache()


def test_dry_run_bez_konta_idzie_dalej(monkeypatch):
    """Podgląd nic nie zapisuje na konto, więc awaria bazy go nie przerywa."""
    import footstats.daily_agent as da

    class _Dalej(Exception):
        pass

    def _brak():
        raise BrakKontaAdmina("baza lezy")

    def _bankroll(_args, uid):
        assert uid == 0
        raise _Dalej

    monkeypatch.setattr("footstats.utils.admin_user.resolve_admin_user_id", _brak)
    monkeypatch.setattr(da, "_zbierz_migawke_kursow", lambda **_k: None)
    monkeypatch.setattr(da, "_bankroll_do_przebiegu", _bankroll)
    monkeypatch.setattr("sys.argv", ["daily_agent", "--faza", "final", "--dry-run"])
    with pytest.raises(_Dalej):
        da.main()


def test_operator_pyta_o_konto_dopiero_przy_uzyciu(monkeypatch, tmp_path):
    import footstats.operator.workflow as wf

    def _brak():
        raise BrakKontaAdmina("baza lezy")

    monkeypatch.setattr(wf, "resolve_admin_user_id", _brak)
    monkeypatch.setattr(wf, "STATE_FILE", tmp_path / "latest.json")
    operator = wf.OperatorWorkflow(dry_run=True)      # preflight ma ruszyć bez bazy
    operator._save_state("preflight", {"ok": True})
    with pytest.raises(BrakKontaAdmina):
        _ = operator.user_id


def test_zapis_kuponu_bez_konta_nie_wywraca_przebiegu(monkeypatch):
    import footstats.core.coupon_tracker as ct
    from footstats.core.daily_io import _zapisz_kupon_do_db

    def _brak():
        raise BrakKontaAdmina("baza lezy")

    zapisane: list = []
    monkeypatch.setattr("footstats.utils.admin_user.resolve_admin_user_id", _brak)
    monkeypatch.setattr(ct, "save_coupon", lambda **k: zapisane.append(k))
    assert _zapisz_kupon_do_db([], "final", None, 5.0, 2.0) is None
    assert zapisane == []
