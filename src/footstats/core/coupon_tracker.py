"""coupon_tracker.py – CRUD dla kuponów FootStats.
user_id=1 domyślnie (daily_agent / system). API routes przekazują real user_id.
"""

import json
from functools import cache
from footstats.utils.db import connect as _connect

# Statusy kuponu
STATUS_DRAFT   = "DRAFT"
STATUS_ACTIVE  = "ACTIVE"
STATUS_WON     = "WON"
STATUS_LOST    = "LOST"
STATUS_PARTIAL = "PARTIAL"
STATUS_VOID    = "VOID"

PODATEK_PL = 0.12  # podatek od stawki w zakładach bukmacherskich w Polsce


def wyplata_po_podatku(stake: float, kurs: float) -> float:
    """Realna wypłata wygranego kuponu RĘCZNEGO: podatek 12% zabiera się ze stawki.

    Kupony AI/systemu celowo zostają brutto (stake * kurs) — są powiązane
    z `credit_win` i papierowym bankrollem, którego ta funkcja nie dotyka.
    """
    return round(stake * (1 - PODATEK_PL) * kurs, 2)


ACTIVE_STATUSES = (STATUS_DRAFT, STATUS_ACTIVE)
VALID_STATUSES = {STATUS_DRAFT, STATUS_ACTIVE, STATUS_WON, STATUS_LOST, STATUS_PARTIAL, STATUS_VOID}


# _connect imported from footstats.utils.db


def _exec(fn):
    """Otwiera połączenie, wykonuje fn(conn), commituje i zamyka."""
    with _connect() as conn:
        return fn(conn)


@cache
def init_coupon_tables() -> None:
    """Tworzy tabele coupons i migruje predictions. Bezpieczne wielokrotne wywołanie.

    RAZ na proces: `ALTER TABLE` bierze wyłączną blokadę `predictions` nawet wtedy,
    gdy kolumna istnieje, a funkcję woła każdy zapis i odczyt kuponu. Po wyjątku
    `cache` niczego nie zapamiętuje, więc następne wywołanie próbuje ponownie.
    """
    def _fn(conn):
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS coupons (
                id               SERIAL PRIMARY KEY,
                created_at       TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                phase            TEXT NOT NULL DEFAULT '',
                status           TEXT NOT NULL DEFAULT 'DRAFT',
                kupon_type       TEXT NOT NULL DEFAULT '',
                legs_json        TEXT NOT NULL DEFAULT '[]',
                total_odds       REAL,
                stake_pln        REAL,
                payout_pln       REAL,
                roi_pct          REAL,
                groq_reasoning   TEXT,
                decision_score   INTEGER,
                match_date_first TEXT,
                bookmaker        TEXT,
                user_id          INTEGER,
                settled_at       TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS idx_coupon_status  ON coupons(status);
            CREATE INDEX IF NOT EXISTS idx_coupon_created ON coupons(created_at);
            CREATE INDEX IF NOT EXISTS idx_coupon_user    ON coupons(user_id)
        """)
        conn.execute(
            "ALTER TABLE predictions ADD COLUMN IF NOT EXISTS coupon_id INTEGER REFERENCES coupons(id)"
        )
    _exec(_fn)


def save_coupon(
    phase: str,
    kupon_type: str,
    legs: list[dict],
    total_odds: float | None = None,
    stake_pln: float | None = None,
    groq_reasoning: str = "",
    decision_score: int | None = None,
    match_date_first: str | None = None,
    bookmaker: str | None = None,
    user_id: int = 1,
    shared: bool = False,
) -> int:
    """Zapisuje nowy kupon (status=DRAFT). Zwraca id."""
    init_coupon_tables()
    legs_json = json.dumps(legs, ensure_ascii=False)

    def _fn(conn):
        row = conn.execute(
            """
            INSERT INTO coupons
                (phase, status, kupon_type, legs_json, total_odds, stake_pln,
                 groq_reasoning, decision_score, match_date_first, bookmaker, user_id, shared)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id
            """,
            (phase, STATUS_DRAFT, kupon_type, legs_json,
             total_odds, stake_pln, groq_reasoning, decision_score, match_date_first,
             bookmaker, user_id, shared),
        ).fetchone()
        return row["id"]
    return _exec(_fn)


def update_coupon_status(
    coupon_id: int,
    status: str,
    payout_pln: float | None = None,
    expected_status: str | None = None,
    legs_json: str | None = None,
) -> bool:
    """
    Aktualizuje status kuponu. Jeśli payout_pln podany — oblicza roi_pct.

    status: 'DRAFT' | 'ACTIVE' | 'WON' | 'LOST' | 'PARTIAL' | 'VOID'
    expected_status: CAS-guard (D3) — UPDATE tylko gdy kupon MA ten status
    (np. 'ACTIVE'); chroni przed podwójnym rozliczeniem przy równoległych
    ścieżkach settle (evening_agent vs settle_active_coupons).
    legs_json: nowy JSON nóg (np. z wynikami) zapisywany w TEJ SAMEJ instrukcji co
    status, więc pod tym samym warunkiem CAS; None = nogi bez zmian.
    Zwraca True gdy wiersz faktycznie zmieniony.
    """
    init_coupon_tables()
    if status not in VALID_STATUSES:
        raise ValueError(f"Nieprawidłowy status kuponu: {status!r}")

    def _fn(conn):
        roi_pct = None
        if payout_pln is not None:
            row = conn.execute(
                "SELECT stake_pln FROM coupons WHERE id=?", (coupon_id,)
            ).fetchone()
            if row and row["stake_pln"]:
                roi_pct = round(
                    (payout_pln - row["stake_pln"]) / row["stake_pln"] * 100, 1
                )
        # settled_at: pierwszy moment wyjścia z DRAFT/ACTIVE. COALESCE chroni
        # znacznik przy korekcie wypłaty (WON→WON); statusy otwarte go nie ruszają.
        otwarty = status in ACTIVE_STATUSES
        if expected_status is not None:
            cur = conn.execute(
                "UPDATE coupons SET status=?, payout_pln=?, roi_pct=?, "
                "legs_json = COALESCE(?, legs_json), "
                "settled_at = CASE WHEN ? THEN settled_at "
                "ELSE COALESCE(settled_at, CURRENT_TIMESTAMP) END "
                "WHERE id=? AND status=?",
                (status, payout_pln, roi_pct, legs_json, otwarty, coupon_id,
                 expected_status),
            )
        else:
            cur = conn.execute(
                "UPDATE coupons SET status=?, payout_pln=?, roi_pct=?, "
                "legs_json = COALESCE(?, legs_json), "
                "settled_at = CASE WHEN ? THEN settled_at "
                "ELSE COALESCE(settled_at, CURRENT_TIMESTAMP) END "
                "WHERE id=?",
                (status, payout_pln, roi_pct, legs_json, otwarty, coupon_id),
            )
        return (cur.rowcount or 0) == 1
    return bool(_exec(_fn))


def get_active_coupons(user_id: "int | None" = 1) -> list:
    """Zwraca kupony DRAFT/ACTIVE od najnowszych.

    user_id=None → WSZYSCY użytkownicy (do rozliczeń evening_agent — kupony System=408,
    admin=2 i realnych userów; wcześniej default=1 zwracał 0 bo nikt nie miał user_id=1).
    """
    init_coupon_tables()

    def _fn(conn):
        if user_id is None:
            return conn.execute(
                "SELECT * FROM coupons WHERE status IN (?, ?) ORDER BY created_at DESC",
                (*ACTIVE_STATUSES,),
            ).fetchall()
        return conn.execute(
            "SELECT * FROM coupons WHERE status IN (?, ?) AND user_id = ? ORDER BY created_at DESC",
            (*ACTIVE_STATUSES, user_id),
        ).fetchall()
    return _exec(_fn)


def get_draft_today(user_id: int = 1) -> "dict | None":
    """Zwraca dzisiejszy kupon DRAFT lub None."""
    init_coupon_tables()
    from datetime import datetime, timezone
    dzis = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def _fn(conn):
        return conn.execute(
            """
            SELECT * FROM coupons
            WHERE status = 'DRAFT'
              AND date(created_at) = ?
              AND user_id = ?
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (dzis, user_id),
        ).fetchone()
    return _exec(_fn)


def promote_to_active(
    coupon_id: int,
    legs: list[dict] | None = None,
    groq_reasoning: str = "",
    decision_score: int | None = None,
    total_odds: float | None = None,
) -> None:
    """
    Promuje kupon DRAFT → ACTIVE (faza final).
    Opcjonalnie aktualizuje nogi, reasoning i score z analizy finalnej.
    """
    init_coupon_tables()
    legs_json = json.dumps(legs, ensure_ascii=False) if legs is not None else None

    def _fn(conn):
        if legs_json is not None:
            conn.execute(
                """
                UPDATE coupons
                SET status        = 'ACTIVE',
                    phase         = 'final',
                    legs_json     = ?,
                    groq_reasoning = ?,
                    decision_score = COALESCE(?, decision_score),
                    total_odds    = COALESCE(?, total_odds)
                WHERE id = ?
                """,
                (legs_json, groq_reasoning, decision_score, total_odds, coupon_id),
            )
        else:
            conn.execute(
                "UPDATE coupons SET status='ACTIVE', phase='final' WHERE id=?",
                (coupon_id,),
            )
    _exec(_fn)


def get_coupon_legs(coupon_id: int) -> list[dict]:
    """Zwraca listę nóg kuponu jako list[dict]. Pusty list jeśli kupon nie istnieje."""
    init_coupon_tables()

    def _fn(conn):
        row = conn.execute(
            "SELECT legs_json FROM coupons WHERE id=?", (coupon_id,)
        ).fetchone()
        if not row:
            return []
        return json.loads(row["legs_json"])
    return _exec(_fn)
