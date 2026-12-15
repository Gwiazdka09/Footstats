"""Database migration runner — SQLite + PostgreSQL dual-dialect support."""
from __future__ import annotations

import logging
import os
import sqlite3
from typing import Literal

_log = logging.getLogger(__name__)

# Błędy bazy łapane w krokach best-effort (`_utwardz_supabase`).
try:
    import psycopg2
    from psycopg2 import errors as _pg
    _DB_ERRORS: tuple = (RuntimeError, ValueError, KeyError, sqlite3.Error, psycopg2.Error)
    # Jedyne błędy Postgresa, które wolno zignorować: obiekt już istnieje
    # (ponowne uruchomienie). DuplicateTable obejmuje też indeksy.
    _PG_JUZ_ISTNIEJE: tuple = (_pg.DuplicateColumn, _pg.DuplicateTable, _pg.DuplicateObject)
except ImportError:  # psycopg2 opcjonalny w dev-SQLite
    _DB_ERRORS = (RuntimeError, ValueError, KeyError, sqlite3.Error)
    _PG_JUZ_ISTNIEJE = ()

# Wspólny klucz blokady dla wszystkich procesów migrujących (API i joby).
_KLUCZ_BLOKADY_MIGRACJI = 7_203_319


def _juz_istnieje(blad: Exception) -> bool:
    """Czy błąd oznacza wyłącznie „kolumna/tabela/indeks już istnieje”."""
    if isinstance(blad, sqlite3.OperationalError):
        tekst = str(blad).lower()
        return "duplicate column name" in tekst or "already exists" in tekst
    return isinstance(blad, _PG_JUZ_ISTNIEJE)


def _exec_statements(conn, statements: list[str], dialect: str) -> None:
    """Wykonuje DDL statement-po-statemencie z SAVEPOINT.

    Na PostgreSQL błędny statement (idempotentny re-run: kolumna już istnieje)
    abortuje CAŁĄ transakcję → kolejny INSERT do schema_migrations by padł →
    crash startupu. SAVEPOINT izoluje błąd do jednego statementu; po błędzie
    ROLLBACK TO przywraca transakcję i migracja kontynuuje.

    Tolerowane jest TYLKO „już istnieje”. Każdy inny błąd propaguje: dawniej był
    połykany, a wersja i tak trafiała do `schema_migrations`, więc nieudana
    migracja nigdy się nie powtarzała.
    """
    for sql in statements:
        s = sql.strip()
        if not s or s.startswith("--"):
            continue
        conn.execute("SAVEPOINT mig_stmt")
        try:
            conn.execute(sql)
            conn.execute("RELEASE SAVEPOINT mig_stmt")
        except Exception as e:  # noqa: BLE001 — wszystko poza „już istnieje” leci dalej
            if not _juz_istnieje(e):
                raise
            conn.execute("ROLLBACK TO SAVEPOINT mig_stmt")
            conn.execute("RELEASE SAVEPOINT mig_stmt")
            _log.info("Pominięto w %s (już istnieje): %s", dialect, e)


def _detect_dialect(conn) -> Literal["sqlite", "postgresql"]:
    """Detect database type by attempting a PostgreSQL-specific query.

    Błąd Postgresa propaguje — to awaria połączenia, a nie dowód na SQLite.
    """
    try:
        conn.execute("SELECT version()")
        return "postgresql"
    except sqlite3.Error:
        return "sqlite"


def _get_migrations_for_dialect(dialect: Literal["sqlite", "postgresql"]) -> list[tuple[int, str, list[str]]]:
    """Return migration SQL statements appropriate for the detected dialect."""

    if dialect == "sqlite":
        return [
            (
                1,
                "create_users_table",
                [
                    """CREATE TABLE IF NOT EXISTS users (
                        id            INTEGER PRIMARY KEY AUTOINCREMENT,
                        username      TEXT NOT NULL UNIQUE,
                        password_hash TEXT NOT NULL,
                        email         TEXT UNIQUE,
                        created_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        is_active     BOOLEAN NOT NULL DEFAULT TRUE
                    )""",
                    "CREATE INDEX IF NOT EXISTS idx_users_username ON users(username)",
                ],
            ),
            (
                2,
                "add_user_id_to_user_tables",
                [
                    "INSERT OR IGNORE INTO users (id, username, password_hash) VALUES (1, 'admin', 'changeme')",
                    "ALTER TABLE coupons ADD COLUMN user_id INTEGER REFERENCES users(id)",
                    "UPDATE coupons SET user_id = 1 WHERE user_id IS NULL",
                    "CREATE INDEX IF NOT EXISTS idx_coupons_user ON coupons(user_id)",
                    "ALTER TABLE bankroll_state ADD COLUMN user_id INTEGER REFERENCES users(id)",
                    "UPDATE bankroll_state SET user_id = 1 WHERE user_id IS NULL",
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_bankroll_state_user ON bankroll_state(user_id)",
                    "ALTER TABLE bankroll_history ADD COLUMN user_id INTEGER REFERENCES users(id)",
                    "UPDATE bankroll_history SET user_id = 1 WHERE user_id IS NULL",
                    "CREATE INDEX IF NOT EXISTS idx_bankroll_history_user ON bankroll_history(user_id)",
                    "ALTER TABLE bot_settings ADD COLUMN user_id INTEGER DEFAULT 1",
                    "UPDATE bot_settings SET user_id = 1 WHERE user_id IS NULL",
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_bot_settings_user_key ON bot_settings(user_id, key)",
                ],
            ),
            (
                3,
                "fix_bankroll_state_id_generation",
                ["-- SQLite auto-increments by default, no sequence needed"],
            ),
            (
                4,
                "add_is_admin_to_users",
                [
                    "ALTER TABLE users ADD COLUMN is_admin BOOLEAN NOT NULL DEFAULT FALSE",
                    "UPDATE users SET is_admin = TRUE WHERE username = 'admin'",
                ],
            ),
            (
                5,
                "add_shared_to_coupons_and_system_user",
                [
                    "ALTER TABLE coupons ADD COLUMN shared BOOLEAN NOT NULL DEFAULT FALSE",
                    "CREATE INDEX IF NOT EXISTS idx_coupons_shared ON coupons(shared)",
                    "INSERT OR IGNORE INTO users (username, password_hash, is_active, is_admin)"
                    " VALUES ('System', 'system-no-login', TRUE, FALSE)",
                ],
            ),
            (
                6,
                "add_telegram_chat_id_to_users",
                [
                    "ALTER TABLE users ADD COLUMN telegram_chat_id TEXT",
                ],
            ),
            (
                7,
                "add_telegram_link_nonce_to_users",
                [
                    "ALTER TABLE users ADD COLUMN telegram_link_nonce TEXT",
                    "ALTER TABLE users ADD COLUMN telegram_link_nonce_exp TIMESTAMP",
                ],
            ),
            (
                8,
                "add_prob_columns_to_predictions",
                [
                    "ALTER TABLE predictions ADD COLUMN prob_home REAL",
                    "ALTER TABLE predictions ADD COLUMN prob_draw REAL",
                    "ALTER TABLE predictions ADD COLUMN prob_away REAL",
                ],
            ),
            (
                9,
                "add_bookmaker_to_coupons",
                [
                    "ALTER TABLE coupons ADD COLUMN bookmaker TEXT",
                ],
            ),
            (
                10,
                "add_model_source_to_predictions",
                [
                    "ALTER TABLE predictions ADD COLUMN model_source TEXT NOT NULL DEFAULT ''",
                    "UPDATE predictions SET model_source = 'bzzoiro-ml' WHERE model_source = ''",
                    "CREATE INDEX IF NOT EXISTS idx_predictions_model_source"
                    " ON predictions(model_source)",
                ],
            ),
            (
                11,
                "add_clv_closing_odds_to_predictions",
                [
                    "ALTER TABLE predictions ADD COLUMN clv_closing_odds REAL",
                ],
            ),
            (
                12,
                "add_settle_attempts_to_predictions",
                [
                    "ALTER TABLE predictions ADD COLUMN settle_attempts INTEGER DEFAULT 0",
                ],
            ),
            (
                13,
                "add_odds_verified_to_predictions",
                [
                    "ALTER TABLE predictions ADD COLUMN odds_verified INTEGER DEFAULT 0",
                ],
            ),
            (
                14,
                "add_token_version_to_users",
                [
                    "ALTER TABLE users ADD COLUMN token_version INTEGER DEFAULT 0",
                ],
            ),
            (
                15,
                "add_lockout_to_users",
                [
                    "ALTER TABLE users ADD COLUMN failed_attempts INTEGER DEFAULT 0",
                    "ALTER TABLE users ADD COLUMN locked_until TIMESTAMP",
                ],
            ),
            # Pilot rozrzutu kursow (spec 2026-08-27). Zbieramy SUROWE kwoty per
            # bukmacher — `odds_api.mapuj_wydarzenie` bierze mediane i gubi nazwe
            # ksiazki, przez co rozrzut byl liczony i wyrzucany przy kazdym zapytaniu.
            # `line` NOT NULL DEFAULT 0: w Postgresie dwa NULL-e sa rozne, wiec
            # NULL rozbroilby indeks unikalny i ten sam wiersz h2h dalby sie
            # wstawic wielokrotnie. 0 = rynek bez linii, 2.5 = linia totals.
            (
                16,
                "create_odds_snapshots",
                [
                    """CREATE TABLE IF NOT EXISTS odds_snapshots (
                        id            INTEGER PRIMARY KEY AUTOINCREMENT,
                        captured_at   TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        snapshot_date TEXT NOT NULL,
                        sport_key     TEXT NOT NULL,
                        event_id      TEXT NOT NULL,
                        commence_time TEXT,
                        team_home     TEXT NOT NULL,
                        team_away     TEXT NOT NULL,
                        market        TEXT NOT NULL,
                        line          REAL NOT NULL DEFAULT 0,
                        outcome       TEXT NOT NULL,
                        bookmaker     TEXT NOT NULL,
                        price         REAL NOT NULL
                    )""",
                    "CREATE UNIQUE INDEX IF NOT EXISTS ux_odds_snapshots_dzien"
                    " ON odds_snapshots (snapshot_date, event_id, market, line,"
                    " outcome, bookmaker)",
                    "CREATE INDEX IF NOT EXISTS ix_odds_snapshots_sport"
                    " ON odds_snapshots (sport_key, snapshot_date)",
                ],
            ),
            *_MIGRACJE_LEADERBOARD,
        ]
    else:  # postgresql
        return [
            (
                1,
                "create_users_table",
                [
                    """CREATE TABLE IF NOT EXISTS users (
                        id            SERIAL PRIMARY KEY,
                        username      TEXT NOT NULL UNIQUE,
                        password_hash TEXT NOT NULL,
                        email         TEXT UNIQUE,
                        created_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        is_active     BOOLEAN NOT NULL DEFAULT TRUE
                    )""",
                    "CREATE INDEX IF NOT EXISTS idx_users_username ON users(username)",
                ],
            ),
            (
                2,
                "add_user_id_to_user_tables",
                [
                    "INSERT INTO users (id, username, password_hash) VALUES (1, 'admin', 'changeme') ON CONFLICT DO NOTHING",
                    "SELECT setval(pg_get_serial_sequence('users', 'id'), COALESCE((SELECT MAX(id) FROM users), 1))",
                    "ALTER TABLE coupons ADD COLUMN IF NOT EXISTS user_id INTEGER REFERENCES users(id)",
                    "UPDATE coupons SET user_id = 1 WHERE user_id IS NULL",
                    "CREATE INDEX IF NOT EXISTS idx_coupons_user ON coupons(user_id)",
                    "ALTER TABLE bankroll_state DROP CONSTRAINT IF EXISTS bankroll_state_id_check",
                    "ALTER TABLE bankroll_state ADD COLUMN IF NOT EXISTS user_id INTEGER REFERENCES users(id)",
                    "UPDATE bankroll_state SET user_id = 1 WHERE user_id IS NULL",
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_bankroll_state_user ON bankroll_state(user_id)",
                    "ALTER TABLE bankroll_history ADD COLUMN IF NOT EXISTS user_id INTEGER REFERENCES users(id)",
                    "UPDATE bankroll_history SET user_id = 1 WHERE user_id IS NULL",
                    "CREATE INDEX IF NOT EXISTS idx_bankroll_history_user ON bankroll_history(user_id)",
                    "ALTER TABLE bot_settings DROP CONSTRAINT IF EXISTS bot_settings_pkey",
                    "ALTER TABLE bot_settings ADD COLUMN IF NOT EXISTS user_id INTEGER DEFAULT 1",
                    "UPDATE bot_settings SET user_id = 1 WHERE user_id IS NULL",
                    "ALTER TABLE bot_settings ALTER COLUMN user_id SET NOT NULL",
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_bot_settings_user_key ON bot_settings(user_id, key)",
                ],
            ),
            (
                3,
                "fix_bankroll_state_id_generation",
                [
                    "CREATE SEQUENCE IF NOT EXISTS bankroll_state_id_seq",
                    "SELECT setval('bankroll_state_id_seq', COALESCE((SELECT MAX(id) FROM bankroll_state), 0) + 1)",
                    "ALTER TABLE bankroll_state ALTER COLUMN id SET DEFAULT nextval('bankroll_state_id_seq')",
                ],
            ),
            (
                4,
                "add_is_admin_to_users",
                [
                    "ALTER TABLE users ADD COLUMN IF NOT EXISTS is_admin BOOLEAN NOT NULL DEFAULT FALSE",
                    "UPDATE users SET is_admin = TRUE WHERE username = 'admin'",
                ],
            ),
            (
                5,
                "add_shared_to_coupons_and_system_user",
                [
                    "ALTER TABLE coupons ADD COLUMN IF NOT EXISTS shared BOOLEAN NOT NULL DEFAULT FALSE",
                    "CREATE INDEX IF NOT EXISTS idx_coupons_shared ON coupons(shared)",
                    "INSERT INTO users (username, password_hash, is_active, is_admin)"
                    " VALUES ('System', 'system-no-login', TRUE, FALSE) ON CONFLICT (username) DO NOTHING",
                ],
            ),
            (
                6,
                "add_telegram_chat_id_to_users",
                [
                    "ALTER TABLE users ADD COLUMN IF NOT EXISTS telegram_chat_id TEXT",
                ],
            ),
            (
                7,
                "add_telegram_link_nonce_to_users",
                [
                    "ALTER TABLE users ADD COLUMN IF NOT EXISTS telegram_link_nonce TEXT",
                    "ALTER TABLE users ADD COLUMN IF NOT EXISTS telegram_link_nonce_exp TIMESTAMP",
                ],
            ),
            (
                8,
                "add_prob_columns_to_predictions",
                [
                    "ALTER TABLE predictions ADD COLUMN IF NOT EXISTS prob_home REAL",
                    "ALTER TABLE predictions ADD COLUMN IF NOT EXISTS prob_draw REAL",
                    "ALTER TABLE predictions ADD COLUMN IF NOT EXISTS prob_away REAL",
                ],
            ),
            (
                9,
                "add_bookmaker_to_coupons",
                [
                    "ALTER TABLE coupons ADD COLUMN IF NOT EXISTS bookmaker TEXT",
                ],
            ),
            # Do 2026-08-07 obrazy produkcyjne nie mialy pyarrow, wiec
            # `load_cached()` wywalalo sie w kazdym kontenerze, a quick_picks
            # cicho schodzil z Poissona-DC na Bzzoiro-ML. KAZDY wiersz istniejacy
            # w chwili tej migracji pochodzi wiec z fallbacku — stad backfill.
            # WHERE jest istotne: przy re-runie nie wolno przestemplowac
            # predykcji Poissona na Bzzoiro.
            (
                10,
                "add_model_source_to_predictions",
                [
                    "ALTER TABLE predictions ADD COLUMN IF NOT EXISTS model_source"
                    " TEXT NOT NULL DEFAULT ''",
                    "UPDATE predictions SET model_source = 'bzzoiro-ml' WHERE model_source = ''",
                    "CREATE INDEX IF NOT EXISTS idx_predictions_model_source"
                    " ON predictions(model_source)",
                ],
            ),
            # `clv_tracker._ensure_clv_column` probowalo dodac te kolumne samo,
            # ale robilo to w `try/except Exception: pass` — a taki except polyka
            # nie tylko "kolumna juz istnieje", tylko KAZDY blad. Sprawdzone na
            # produkcji 09.08.2026: kolumny nie bylo wcale
            #   psycopg2.errors.UndefinedColumn: column "clv_closing_odds" does not exist
            # wiec `record_closing_odds` nie mial gdzie pisac, a CLV nie dzialalo
            # od poczatku i nikt sie nie dowiedzial. Migracja wykona sie raz
            # i GLOSNO padnie, gdy sie nie uda.
            (
                11,
                "add_clv_closing_odds_to_predictions",
                [
                    "ALTER TABLE predictions ADD COLUMN IF NOT EXISTS"
                    " clv_closing_odds DOUBLE PRECISION",
                ],
            ),
            # Licznik prob rozliczenia. Bez niego nadrabianie zaleglosci nie ma
            # jak odroznic "jeszcze nie probowalismy" od "zadne zrodlo tego nie
            # ma" i skanowaloby 82 martwe rekordy przy kazdym przebiegu,
            # zjadajac limit requestow przeznaczony na swieze mecze.
            (
                12,
                "add_settle_attempts_to_predictions",
                [
                    "ALTER TABLE predictions ADD COLUMN IF NOT EXISTS"
                    " settle_attempts INTEGER DEFAULT 0",
                ],
            ),
            (
                13,
                "add_odds_verified_to_predictions",
                [
                    "ALTER TABLE predictions ADD COLUMN IF NOT EXISTS"
                    " odds_verified INTEGER DEFAULT 0",
                ],
            ),
            (
                14,
                "add_token_version_to_users",
                [
                    "ALTER TABLE users ADD COLUMN IF NOT EXISTS"
                    " token_version INTEGER DEFAULT 0",
                ],
            ),
            (
                15,
                "add_lockout_to_users",
                [
                    "ALTER TABLE users ADD COLUMN IF NOT EXISTS"
                    " failed_attempts INTEGER DEFAULT 0",
                    "ALTER TABLE users ADD COLUMN IF NOT EXISTS"
                    " locked_until TIMESTAMP",
                ],
            ),
            # Pilot rozrzutu kursow (spec 2026-08-27). Zbieramy SUROWE kwoty per
            # bukmacher — `odds_api.mapuj_wydarzenie` bierze mediane i gubi nazwe
            # ksiazki, przez co rozrzut byl liczony i wyrzucany przy kazdym zapytaniu.
            # `line` NOT NULL DEFAULT 0: w Postgresie dwa NULL-e sa rozne, wiec
            # NULL rozbroilby indeks unikalny i ten sam wiersz h2h dalby sie
            # wstawic wielokrotnie. 0 = rynek bez linii, 2.5 = linia totals.
            (
                16,
                "create_odds_snapshots",
                [
                    """CREATE TABLE IF NOT EXISTS odds_snapshots (
                        id            SERIAL PRIMARY KEY,
                        captured_at   TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        snapshot_date DATE NOT NULL,
                        sport_key     TEXT NOT NULL,
                        event_id      TEXT NOT NULL,
                        commence_time TIMESTAMP,
                        team_home     TEXT NOT NULL,
                        team_away     TEXT NOT NULL,
                        market        TEXT NOT NULL,
                        line          DOUBLE PRECISION NOT NULL DEFAULT 0,
                        outcome       TEXT NOT NULL,
                        bookmaker     TEXT NOT NULL,
                        price         DOUBLE PRECISION NOT NULL
                    )""",
                    "CREATE UNIQUE INDEX IF NOT EXISTS ux_odds_snapshots_dzien"
                    " ON odds_snapshots (snapshot_date, event_id, market, line,"
                    " outcome, bookmaker)",
                    "CREATE INDEX IF NOT EXISTS ix_odds_snapshots_sport"
                    " ON odds_snapshots (sport_key, snapshot_date)",
                ],
            ),
            *_MIGRACJE_LEADERBOARD,
        ]


# Zgoda na ranking, ODDZIELONA od udostepniania pojedynczych kuponow.
#
# Do 04.09.2026 win rate, ROI i zysk liczyly sie WYLACZNIE z kuponow oznaczonych
# `shared`, czyli z podzbioru wybieranego przez samego ocenianego. Udostepniasz
# trafione, chowasz pudla i masz 100% skutecznosci — metryka sterowana selekcja
# nie mierzy niczego. Ten sam mechanizm, przez ktory 14.08 padlo 52 podzbiory,
# tylko wbudowany w produkt jako funkcja.
#
# Rozdzielenie: `users.leaderboard_opt_in` to ZGODA na bycie w rankingu, a wynik
# liczy sie wtedy ze WSZYSTKICH rozliczonych kuponow. `coupons.shared` przestaje
# sterowac liczbami i steruje tylko tym, ktore pojedyncze kupony inni ogladaja.
#
# DEFAULT FALSE takze dla tych, ktorzy juz cos udostepnili. Klikniecie
# „udostepnij" na jednym kuponie NIE jest zgoda na opublikowanie calej historii,
# w tym kuponow, ktorych swiadomie nie pokazali. Zgoda musi byc odrebna.
_MIGRACJE_LEADERBOARD: list[tuple[int, str, list[str]]] = [
    (
        17,
        "add_leaderboard_opt_in_to_users",
        ["ALTER TABLE users ADD COLUMN leaderboard_opt_in BOOLEAN NOT NULL"
         " DEFAULT FALSE"],
    ),
    # Miesiąc i rok urodzenia ('RRRR-MM') — weryfikacja 18+ (decyzja 10.09.2026).
    # Bez dnia: minimalizacja danych z RODO. NULL = konto sprzed tej zmiany,
    # GUI prosi o uzupełnienie przy każdym logowaniu.
    (
        18,
        "add_birth_ym_to_users",
        ["ALTER TABLE users ADD COLUMN birth_ym TEXT"],
    ),
    # Moment rozliczenia kuponu (wyjście z DRAFT/ACTIVE). NULL = kupon sprzed
    # tej zmiany albo wciąż otwarty. Bez tego raport wieczorny nie miał jak
    # policzyć rozliczeń z doby. Składnia wspólna dla SQLite i PostgreSQL;
    # powtórzenie ALTER jest ignorowane przez `_exec_statements` (idempotentne).
    (
        19,
        "add_settled_at_to_coupons",
        ["ALTER TABLE coupons ADD COLUMN settled_at TIMESTAMP"],
    ),
]


def _ensure_migrations_table(conn, dialect: Literal["sqlite", "postgresql"]) -> None:
    """Create schema_migrations table if not exists."""
    if dialect == "sqlite":
        sql = """CREATE TABLE IF NOT EXISTS schema_migrations (
            version     INTEGER PRIMARY KEY,
            description TEXT,
            applied_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )"""
    else:
        sql = """CREATE TABLE IF NOT EXISTS schema_migrations (
            version     INTEGER PRIMARY KEY,
            description TEXT,
            applied_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )"""
        # `IF NOT EXISTS` nie chroni przed równoległym CREATE: na pustej bazie
        # drugi proces dostawał UniqueViolation z katalogu systemowego.
        brak_tabeli = conn.execute(
            "SELECT 1 AS brak WHERE to_regclass('schema_migrations') IS NULL"
        ).fetchall()
        if brak_tabeli:
            conn.execute("SET LOCAL lock_timeout = '30s'")
            conn.execute("SELECT pg_advisory_xact_lock(?)", (_KLUCZ_BLOKADY_MIGRACJI,))
    conn.execute(sql)
    conn.commit()


_UTWARDZ_SUPABASE_SQL = """DO $$
DECLARE
    t text;
    r text;
BEGIN
    -- No-op dla tabel z włączonym RLS (bez blokad ACCESS EXCLUSIVE); lock_timeout chroni start.
    -- REVOKE są bezwarunkowe (gdy rola istnieje): tanie, a warunek na grantach tabel
    -- przepuszczał granty sekwencji, funkcji i uprawnienia domyślne. Grantów dla PUBLIC
    -- w schemacie public nie ma (sprawdzone 6.11), a RLS bez polityk i tak daje 0 wierszy.
    PERFORM set_config('lock_timeout', '5s', true);
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        FOR t IN SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                 WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND NOT c.relrowsecurity LOOP
            EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', t);
        END LOOP;
        FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
                EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA public FROM %I', r);
                EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM %I', r);
                EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM %I', r);
                EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM %I', r);
                EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM %I', r);
                EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON FUNCTIONS FROM %I', r);
            END IF;
        END LOOP;
    END IF;
END
$$"""


def _utwardz_supabase(conn) -> None:
    """Włącza RLS na tabelach `public` i odbiera granty rolom `anon`/`authenticated`.

    Powód (audyt bezpieczeństwa 5.11): `model_log` i `odds_snapshots` nie miały RLS,
    a `anon`/`authenticated` miały pełne granty — przez PostgREST (URL projektu +
    klucz publishable) dało się je czytać, a wg grantów także kasować. RLS na części
    tabel włączono ręcznie w panelu, nowsze go nie dostały.

    Wywoływane przy KAŻDYM starcie (idempotentne), żeby objąć też tabele dodane
    przyszłymi migracjami. Bez FORCE ROW LEVEL SECURITY: aplikacja łączy się jako
    właściciel (`postgres`), FORCE by ją zablokował. Poza Supabase (brak roli
    `anon`) blok nic nie robi. SQL idzie bez parametrów, więc psycopg2 nie
    interpretuje `%I`. Błąd bazy jest logowany i nie wywraca startu.
    """
    try:
        conn.execute(_UTWARDZ_SUPABASE_SQL)
        conn.commit()
    except _DB_ERRORS as e:
        conn.rollback()
        _log.error("Krok utwardz_supabase nieudany (start trwa dalej): %s", e)


def _zajmij_migracje(conn, version: int) -> bool:
    """Blokuje równoległe migracje na PostgreSQL. False = rywal już zrobił tę wersję.

    Blokada transakcyjna (nie sesyjna): działa przez PgBouncer i zwalnia się sama
    przy commit/rollback. Limit czekania chroni start przed zawieszonym procesem.
    """
    conn.execute("SET LOCAL lock_timeout = '30s'")
    conn.execute("SELECT pg_advisory_xact_lock(?)", (_KLUCZ_BLOKADY_MIGRACJI,))
    wiersz = conn.execute(
        "SELECT version FROM schema_migrations WHERE version = ?", (version,)
    ).fetchone()
    return wiersz is None


def _zastosuj_migracje(dialect: Literal["sqlite", "postgresql"], applied: set[int]) -> None:
    """Wykonuje po kolei brakujące migracje, każdą w osobnej transakcji."""
    from footstats.utils.db import connect

    migrations = _get_migrations_for_dialect(dialect)
    for version, description, statements in migrations:
        if version in applied:
            continue
        _log.info("Migration %d (%s): %s", version, dialect, description)
        with connect() as conn:
            if dialect == "postgresql" and not _zajmij_migracje(conn, version):
                _log.info("Migration %d zrobiona przez inny proces.", version)
                continue
            _exec_statements(conn, statements, dialect)
            # Powtórny wpis wersji (np. starsza wersja aplikacji bez blokady) nie może wywrócić startu.
            conn.execute(
                "INSERT INTO schema_migrations (version, description) VALUES (?, ?)"
                " ON CONFLICT (version) DO NOTHING",
                (version, description),
            )
        _log.info("Migration %d done.", version)

        # CRITICAL: Seed the admin user immediately after creating the users table
        # so that subsequent migrations (like adding foreign keys) don't fail.
        if version == 1:
            seed_admin_user()


def run_migrations() -> None:
    """Apply pending migrations for the detected DB dialect. Safe to call on every startup.

    Nieudana migracja rzuca wyjątek, nie zapisuje wersji i zostanie ponowiona
    przy następnym starcie.
    """
    from footstats.utils.db import connect

    with connect() as conn:
        dialect = _detect_dialect(conn)
        _log.info("Detected dialect: %s", dialect)
        _ensure_migrations_table(conn, dialect)
        applied: set[int] = {
            r["version"]
            for r in conn.execute("SELECT version FROM schema_migrations").fetchall()
        }

    try:
        _zastosuj_migracje(dialect, applied)
    finally:
        # Także po nieudanej migracji: tabele z wcześniejszych wersji nie mogą
        # zostać bez RLS tylko dlatego, że późniejsza padła.
        if dialect == "postgresql":
            with connect() as conn:
                _utwardz_supabase(conn)

    _log.info("All migrations up to date.")


def seed_admin_user() -> None:
    """Upsert admin user from FOOTSTATS_USER / FOOTSTATS_PASSWORD_HASH env vars.

    Zawsze nadpisuje hash - env var jest source of truth dla hasla admina.
    Dzieki temu redeploy z nowym hashem natychmiast dziala.
    """
    username = os.environ.get("FOOTSTATS_USER", "").strip()
    password_hash = os.environ.get("FOOTSTATS_PASSWORD_HASH", "").strip()
    if not username or not password_hash:
        _log.warning(
            "seed_admin_user: FOOTSTATS_USER lub FOOTSTATS_PASSWORD_HASH nie ustawione — "
            "brak usera w DB, logowanie do /preview bedzie niemozliwe."
        )
        return
    import psycopg2.errors as _pg_errors
    from footstats.utils.db import connect

    with connect() as conn:
        try:
            conn.execute(
                "INSERT INTO users (username, password_hash, is_admin, is_active)"
                " VALUES (?, ?, TRUE, TRUE)"
                " ON CONFLICT (username)"
                " DO UPDATE SET password_hash = EXCLUDED.password_hash,"
                " is_admin = TRUE, is_active = TRUE",
                (username, password_hash),
            )
        except _pg_errors.UndefinedColumn:
            # is_admin column not yet added (pre-migration v4) — will be set by v4
            conn.rollback()
            conn.execute(
                "INSERT INTO users (username, password_hash, is_active)"
                " VALUES (?, ?, TRUE)"
                " ON CONFLICT (username)"
                " DO UPDATE SET password_hash = EXCLUDED.password_hash, is_active = TRUE",
                (username, password_hash),
            )
    _log.info("Admin user '%s' seeded/updated.", username)
