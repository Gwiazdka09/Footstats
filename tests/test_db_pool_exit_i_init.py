"""G-du-3/5: __exit__ nie gubi połączenia przy błędzie commitu; pula tworzona raz."""
from __future__ import annotations

import threading
import time

import pytest

from footstats.utils import db


class _FakeRaw:
    def __init__(self, commit_error: bool = False, closed: int = 0) -> None:
        self.commit_error = commit_error
        self.closed = closed

    def commit(self) -> None:
        if self.commit_error:
            raise RuntimeError("commit padł")

    def rollback(self) -> None:
        pass


class _FakePool:
    def __init__(self) -> None:
        self.put: list[tuple[object, bool]] = []

    def putconn(self, raw, close: bool = False) -> None:
        self.put.append((raw, close))


def _conn(raw: _FakeRaw, monkeypatch) -> tuple[db._Conn, _FakePool]:
    pool = _FakePool()
    monkeypatch.setattr(db, "_get_pool", lambda: pool)
    c = object.__new__(db._Conn)
    c._raw = raw
    return c, pool


def test_exit_commit_padl_conn_wraca_do_puli_zamknieta(monkeypatch):
    raw = _FakeRaw(commit_error=True)
    c, pool = _conn(raw, monkeypatch)
    with pytest.raises(RuntimeError):
        c.__exit__(None, None, None)
    assert pool.put == [(raw, True)]


def test_exit_ok_conn_wraca_normalnie(monkeypatch):
    raw = _FakeRaw()
    c, pool = _conn(raw, monkeypatch)
    c.__exit__(None, None, None)
    assert pool.put == [(raw, False)]


def test_close_zamknieta_conn_wraca_z_close_true(monkeypatch):
    raw = _FakeRaw(closed=2)
    c, pool = _conn(raw, monkeypatch)
    c.close()
    assert pool.put == [(raw, True)]


def test_get_pool_tworzona_raz_przy_wspolbieznosci(monkeypatch):
    import psycopg2.pool as pg_pool

    wywolania: list[int] = []

    def _fake_ctor(*a, **kw):
        wywolania.append(1)
        time.sleep(0.05)
        return object()

    monkeypatch.setattr(pg_pool, "ThreadedConnectionPool", _fake_ctor)
    monkeypatch.setattr(db, "_pool", None)
    monkeypatch.setenv("DATABASE_URL", "postgresql://x")
    wyniki: list[object] = []
    watki = [threading.Thread(target=lambda: wyniki.append(db._get_pool()))
             for _ in range(8)]
    for t in watki:
        t.start()
    for t in watki:
        t.join()
    assert len(wywolania) == 1
    assert len({id(w) for w in wyniki}) == 1
