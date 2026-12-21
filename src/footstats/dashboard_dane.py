"""Czyste funkcje danych dashboardu (bez Streamlit — testowalne bez UI).

Wydzielone 21.12.2026 z `dashboard.py` przy poprawkach z przeglądu Gemini
modułu cli (G-cli-5, -6, -7, -9, -10).
"""
from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

import numpy as np
import pandas as pd

from footstats.utils import db as _db

log = logging.getLogger(__name__)

import psycopg2

_BLEDY_POLACZENIA: tuple[type[BaseException], ...] = (
    OSError, ValueError, RuntimeError, psycopg2.Error,
)


@contextmanager
def polacz() -> Iterator[object | None]:
    """Połączenie z bazą albo None, gdy się nie da (G-cli-9).

    Wcześniej `except` obejmował też `yield`, więc wyjątek z ciała `with`
    kończył się drugim `yield` i `RuntimeError: generator didn't stop`,
    a `psycopg2.Error` (np. OperationalError) w ogóle nie był łapany.
    """
    try:
        cm = _db.connect()
        conn = cm.__enter__()
    except _BLEDY_POLACZENIA as exc:
        log.warning("Dashboard: brak połączenia z bazą (%s)", type(exc).__name__)
        yield None
        return
    try:
        yield conn
    except BaseException as exc:
        if not cm.__exit__(type(exc), exc, exc.__traceback__):
            raise
    else:
        cm.__exit__(None, None, None)


def wczytaj_wf_results(sciezka, league_filter: str | None = None) -> pd.DataFrame:
    """Wyniki walk-forward z LOKALNEGO SQLite (G-cli-5).

    `core/walkforward.py` zapisuje `wf_results` wyłącznie do `data/walkforward.db`;
    w Postgresie tej tabeli nie ma, więc zapytanie do prod zawsze kończyło się
    pustą ramką.
    """
    if not sciezka.exists():
        return pd.DataFrame()
    try:
        with sqlite3.connect(sciezka) as con:
            df = pd.read_sql_query("SELECT * FROM wf_results ORDER BY match_date ASC", con)
    except (sqlite3.Error, pd.errors.DatabaseError) as exc:
        log.warning("Dashboard: wf_results nieczytelne (%s)", exc)
        return pd.DataFrame()
    if league_filter and "league" in df.columns:
        df = df[df["league"] == league_filter]
    return df


def do_roi(df: pd.DataFrame) -> pd.DataFrame:
    """Wiersze, na których wolno liczyć ROI: kurs jest i jest zweryfikowany (G-cli-7).

    `odds_verified = 0` to surowy kurs od LLM-a (db/schema.py) — `clv_tracker`
    filtruje go tak samo.
    """
    if df.empty or "odds" not in df.columns:
        return df.iloc[0:0]
    wynik = df.dropna(subset=["odds"])
    if "odds_verified" in wynik.columns:
        wynik = wynik[wynik["odds_verified"].fillna(0).astype(int) == 1]
    return wynik


def krzywa_bankrolla(df: pd.DataFrame, stawka: float, start: float) -> pd.DataFrame:
    """P&L, bankroll i ROI kumulatywny w kolejności dat (G-cli-6).

    `roi_cum` dzielone przez numer zakładu 1..N — wcześniej przez stary indeks
    ramki po filtrach i sortowaniu, co zniekształcało krzywą.
    """
    krzywa = df.sort_values("match_date").reset_index(drop=True).copy()
    if "odds" in krzywa.columns:
        wygrana = (krzywa["odds"] - 1) * stawka
    else:
        wygrana = pd.Series(stawka, index=krzywa.index)
    krzywa["pnl"] = np.where(krzywa["tip_correct"] == 1, wygrana, -stawka)
    suma = krzywa["pnl"].cumsum()
    krzywa["bankroll"] = start + suma
    krzywa["roi_cum"] = suma / np.arange(1, len(krzywa) + 1) / stawka * 100
    return krzywa


def od_kiedy_pauza(stan: dict) -> str:
    """Początek pauzy do wyświetlenia; `paused_at: null` nie wywraca widoku (G-cli-10)."""
    return str(stan.get("paused_at") or "?")[:16]
