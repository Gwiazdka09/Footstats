"""Startup-safety: migracje DDL muszą izolować błąd pojedynczego statementu.

Na PostgreSQL błędne zapytanie (np. kolumna już istnieje przy idempotentnym
re-runie) abortuje CAŁĄ transakcję → następny INSERT do schema_migrations padłby
→ crash startupu. SAVEPOINT per-statement izoluje błąd. Tolerowane jest WYŁĄCZNIE
„obiekt już istnieje”; każdy inny błąd propaguje, a wersja nie zostaje zapisana.
"""
import sqlite3
from pathlib import Path

import pytest

import footstats.db.migrations as mig
import footstats.utils.db as udb
from footstats.db.schema import SCHEMAT_BAZOWY


def _juz_istnieje_sqlite(_msg: str = "") -> sqlite3.OperationalError:
    return sqlite3.OperationalError("duplicate column name: x")


class _FakeConn:
    def __init__(self, fail_on=None, exc=_juz_istnieje_sqlite):
        self.calls: list[str] = []
        self.fail_on = fail_on
        self.exc = exc

    def execute(self, sql, params=()):
        s = sql.strip()
        self.calls.append(s)
        if self.fail_on is not None and s == self.fail_on:
            raise self.exc("kolumna już istnieje")
        return None


def test_savepoint_izoluje_blad_i_kontynuuje():
    conn = _FakeConn(fail_on="BAD SQL")
    mig._exec_statements(conn, ["GOOD 1", "BAD SQL", "GOOD 2"], "postgresql")
    # 3 niepuste statementy → 3 SAVEPOINT
    assert conn.calls.count("SAVEPOINT mig_stmt") == 3
    # błędny → ROLLBACK TO SAVEPOINT (recover transakcji)
    assert "ROLLBACK TO SAVEPOINT mig_stmt" in conn.calls
    # kontynuuje PO błędzie (nie przerywa migracji)
    assert "GOOD 2" in conn.calls


def test_pomija_puste_i_komentarze():
    conn = _FakeConn()
    mig._exec_statements(conn, ["", "  ", "-- komentarz", "REAL SQL"], "sqlite")
    assert conn.calls.count("SAVEPOINT mig_stmt") == 1
    assert "REAL SQL" in conn.calls


@pytest.mark.parametrize("nazwa", ["DuplicateColumn", "DuplicateTable", "DuplicateObject"])
def test_pg_juz_istnieje_jest_tolerowane(nazwa: str) -> None:
    errors = pytest.importorskip("psycopg2.errors")
    conn = _FakeConn(fail_on="BAD", exc=getattr(errors, nazwa))
    mig._exec_statements(conn, ["BAD", "GOOD"], "postgresql")
    assert "ROLLBACK TO SAVEPOINT mig_stmt" in conn.calls
    assert "GOOD" in conn.calls


@pytest.mark.parametrize(
    "nazwa", ["UndefinedTable", "SyntaxError", "InsufficientPrivilege", "LockNotAvailable"]
)
def test_pg_realny_blad_propaguje(nazwa: str) -> None:
    errors = pytest.importorskip("psycopg2.errors")
    wyjatek = getattr(errors, nazwa)
    conn = _FakeConn(fail_on="BAD", exc=wyjatek)
    with pytest.raises(wyjatek):
        mig._exec_statements(conn, ["BAD", "GOOD"], "postgresql")
    assert "GOOD" not in conn.calls


def test_nieoczekiwany_blad_propaguje():
    # Błąd niezwiązany z bazą (np. TypeError) NIE jest cicho połykany.
    conn = _FakeConn(fail_on="BOOM", exc=TypeError)
    with pytest.raises(TypeError):
        mig._exec_statements(conn, ["BOOM"], "postgresql")


class _ZamykajacyConn(sqlite3.Connection):
    """Połączenie SQLite zachowujące kontrakt `utils.db._Conn`: commit/rollback + close."""

    def __exit__(self, exc_type, *_) -> bool:
        if exc_type:
            self.rollback()
        else:
            self.commit()
        self.close()
        return False


@pytest.fixture
def baza_sqlite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Plik SQLite w tmp_path zamiast Postgresa; `connect` podmieniamy u źródła."""
    sciezka = tmp_path / "migracje.db"

    def _polacz(wal: bool = True, foreign_keys: bool = True) -> sqlite3.Connection:
        conn = sqlite3.connect(sciezka, factory=_ZamykajacyConn, timeout=5)
        conn.row_factory = sqlite3.Row
        return conn

    monkeypatch.setattr(udb, "connect", _polacz)
    monkeypatch.setattr(mig, "seed_admin_user", lambda: None)
    # Jak na produkcji: schemat bazowy powstaje PRZED migracjami.
    with sqlite3.connect(sciezka) as conn:
        conn.executescript(
            SCHEMAT_BAZOWY.replace("SERIAL PRIMARY KEY", "INTEGER PRIMARY KEY AUTOINCREMENT")
        )
    return sciezka


def _najwyzsza_wersja() -> int:
    return max(v for v, _, _ in mig._get_migrations_for_dialect("sqlite"))


def _liczba_wierszy_wersji(sciezka: Path, version: int) -> int:
    with sqlite3.connect(sciezka) as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM schema_migrations WHERE version = ?", (version,)
        ).fetchone()[0]


def _usun_wiersz_wersji(sciezka: Path, version: int) -> None:
    with sqlite3.connect(sciezka) as conn:
        conn.execute("DELETE FROM schema_migrations WHERE version = ?", (version,))


def test_ponowny_start_po_usunieciu_wiersza_wersji_nie_rzuca(baza_sqlite: Path) -> None:
    # Arrange: pełna migracja, potem wiersz najwyższej wersji znika (ALTER już zrobiony)
    mig.run_migrations()
    najwyzsza = _najwyzsza_wersja()
    _usun_wiersz_wersji(baza_sqlite, najwyzsza)

    # Act: ponowny start nie może wywrócić procesu
    mig.run_migrations()

    # Assert: dokładnie jeden wiersz tej wersji
    assert _liczba_wierszy_wersji(baza_sqlite, najwyzsza) == 1


def test_wyscig_wpis_wersji_tuz_przed_insertem_nie_wywraca_startu(
    baza_sqlite: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange: najwyższa wersja nieukończona; drugi proces zapisze ją tuż po ALTER,
    # a przed INSERT-em tego procesu (symulacja wyścigu API vs job).
    mig.run_migrations()
    najwyzsza = _najwyzsza_wersja()
    _usun_wiersz_wersji(baza_sqlite, najwyzsza)
    statements_najwyzszej = next(
        s for v, _, s in mig._get_migrations_for_dialect("sqlite") if v == najwyzsza
    )
    oryginal_exec = mig._exec_statements

    def _exec_z_rywalem(conn, statements, dialect) -> None:
        oryginal_exec(conn, statements, dialect)
        if statements == statements_najwyzszej:
            with sqlite3.connect(baza_sqlite, timeout=5) as rywal:
                rywal.execute(
                    "INSERT INTO schema_migrations (version, description) VALUES (?, ?)",
                    (najwyzsza, "wpisane_przez_rywala"),
                )

    monkeypatch.setattr(mig, "_exec_statements", _exec_z_rywalem)

    # Act: nie może rzucić IntegrityError
    mig.run_migrations()

    # Assert: jeden wiersz, nadal wpis rywala (ON CONFLICT nie nadpisuje)
    assert _liczba_wierszy_wersji(baza_sqlite, najwyzsza) == 1


def test_nieudana_migracja_nie_zapisuje_wersji(
    baza_sqlite: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    zla = [(1, "zla", ["CREATE TABLE czesc (id INTEGER)", "ALTER TABLE nie_ma ADD COLUMN x TEXT"])]
    monkeypatch.setattr(mig, "_get_migrations_for_dialect", lambda d: zla)

    with pytest.raises(sqlite3.OperationalError):
        mig.run_migrations()

    assert _liczba_wierszy_wersji(baza_sqlite, 1) == 0


def test_migracje_sqlite_dokladaja_user_id(baza_sqlite: Path) -> None:
    mig.run_migrations()
    with sqlite3.connect(baza_sqlite) as conn:
        for tabela in ("coupons", "bankroll_state", "bankroll_history", "bot_settings"):
            kolumny = [w[1] for w in conn.execute(f"PRAGMA table_info({tabela})")]
            assert kolumny.count("user_id") == 1, tabela


class _PgZLockiem:
    """Atrapa Postgresa: rywal (domyślnie) kończy migrację, zanim dostaniemy blokadę."""

    def __init__(self, rywal_skonczyl: bool = True) -> None:
        self.calls: list[str] = []
        self.zablokowane = False
        self.rywal_skonczyl = rywal_skonczyl

    def execute(self, sql: str, params: tuple = ()):
        self.calls.append(sql)
        if "pg_advisory_xact_lock" in sql:
            self.zablokowane = True
        wiersze = [{"version": 1}] if self.zablokowane and self.rywal_skonczyl else []

        class _Wynik:
            def fetchall(self) -> list[dict]:
                return wiersze

            def fetchone(self) -> dict | None:
                return wiersze[0] if wiersze else None

        return _Wynik()

    def commit(self) -> None: ...

    def rollback(self) -> None: ...

    def __enter__(self) -> "_PgZLockiem":
        return self

    def __exit__(self, *_) -> bool:
        return False


def test_pg_po_blokadzie_sprawdza_wersje_ponownie(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _PgZLockiem()
    monkeypatch.setattr(udb, "connect", lambda *a, **k: conn)
    monkeypatch.setattr(mig, "_get_migrations_for_dialect", lambda d: [(1, "x", ["DDL RYWALA"])])
    monkeypatch.setattr(mig, "seed_admin_user", lambda: None)

    mig.run_migrations()

    assert conn.zablokowane
    assert "DDL RYWALA" not in conn.calls


def test_wykrywanie_dialektu_nie_maskuje_bledu_postgresa() -> None:
    errors = pytest.importorskip("psycopg2.errors")
    conn = _FakeConn(fail_on="SELECT version()", exc=errors.InsufficientPrivilege)
    with pytest.raises(errors.InsufficientPrivilege):
        mig._detect_dialect(conn)


@pytest.mark.parametrize("modul", ["daily_agent.py", "evening_agent.py"])
def test_job_przezywa_blad_postgresa_w_migracjach(modul: str) -> None:
    """Migracje rzucają teraz psycopg2.Error — job ma to zalogować, nie paść."""
    zrodlo = (Path(mig.__file__).parents[1] / modul).read_text(encoding="utf-8")
    po_migracjach = zrodlo.split("        run_migrations()\n", 1)[1]
    assert "psycopg2.Error" in po_migracjach.splitlines()[0]


def test_pg_po_blokadzie_wykonuje_migracje_gdy_rywala_nie_bylo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Druga połowa kontraktu: blokada ma szeregować, a nie pomijać zawsze."""
    conn = _PgZLockiem(rywal_skonczyl=False)
    monkeypatch.setattr(udb, "connect", lambda *a, **k: conn)
    monkeypatch.setattr(mig, "_get_migrations_for_dialect", lambda d: [(1, "x", ["MOJE DDL"])])
    monkeypatch.setattr(mig, "seed_admin_user", lambda: None)

    mig.run_migrations()

    blokada = next(i for i, sql in enumerate(conn.calls) if "pg_advisory_xact_lock" in sql)
    assert blokada < conn.calls.index("MOJE DDL")
    assert any("INSERT INTO schema_migrations" in sql for sql in conn.calls)


@pytest.mark.parametrize("brak_tabeli", [True, False])
def test_pg_zakladanie_tabeli_wersji_pod_blokada_tylko_na_pustej_bazie(brak_tabeli: bool) -> None:
    """Dwa starty na pustej bazie: bez blokady drugi pada na CREATE TABLE IF NOT EXISTS."""
    class _Conn(_PgZLockiem):
        def execute(self, sql: str, params: tuple = ()):
            self.rywal_skonczyl = False
            wynik = super().execute(sql, params)
            if "to_regclass" in sql and brak_tabeli:
                wynik.fetchall = lambda: [{"brak": 1}]
            return wynik

    conn = _Conn()
    mig._ensure_migrations_table(conn, "postgresql")

    assert conn.zablokowane is brak_tabeli
    assert "CREATE TABLE" in conn.calls[-1]
