"""Bankroll endpoints."""
import logging
import math
from datetime import datetime
from typing import Annotated

import psycopg2
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from footstats.api.auth import require_auth
from footstats.utils.db import connect as _connect

_log = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["bankroll"])


_MAX_SALDO = 10_000_000.0


class BankrollUpdate(BaseModel):
    balance: float


@router.post("/bankroll")
def update_bankroll(data: BankrollUpdate, user_id: int = Depends(require_auth)):
    # NaN/inf przechodzą `< 0`, a zapisane psują JSON i kontrolę salda przy kuponie.
    if not math.isfinite(data.balance) or data.balance > _MAX_SALDO:
        raise HTTPException(
            status_code=400, detail=f"Saldo musi być liczbą od 0 do {_MAX_SALDO:.0f}"
        )
    if data.balance < 0:
        raise HTTPException(status_code=400, detail="Saldo nie może być ujemne")
    try:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with _connect() as conn:
            conn.execute(
                "INSERT INTO bankroll_state (user_id, balance, updated_at) VALUES (?, ?, ?)"
                " ON CONFLICT (user_id) DO UPDATE"
                " SET balance=EXCLUDED.balance, updated_at=EXCLUDED.updated_at",
                (user_id, data.balance, now),
            )
        return {"ok": True, "balance": data.balance, "updated_at": now}
    except psycopg2.Error as e:
        _log.error("update_bankroll error: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="Błąd serwera — szczegóły w logach")


@router.get("/bankroll/history")
def get_bankroll_history(limit: Annotated[int, Query(ge=1, le=1000)] = 50, user_id: int = Depends(require_auth)):
    try:
        with _connect() as conn:
            rows = conn.execute(
                "SELECT timestamp, new_balance FROM bankroll_history"
                " WHERE user_id = ? ORDER BY timestamp ASC LIMIT ?",
                (user_id, limit),
            ).fetchall()
        return [{"time": str(r["timestamp"])[:16], "balance": r["new_balance"]} for r in rows]
    except psycopg2.Error as e:
        _log.error("get_bankroll_history error: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="Błąd serwera — szczegóły w logach")
