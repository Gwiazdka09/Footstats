"""Testy resolve_admin_user_id."""
import os

import pytest

os.environ.setdefault("JWT_SECRET", "testsecret1234567890abcdef12345678")
os.environ.setdefault("OPERATOR_ADMIN_USERNAME", "admin")

from footstats.utils.admin_user import (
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


def test_resolve_admin_fallback_or_found():
    uid = resolve_admin_user_id(fallback=1)
    assert isinstance(uid, int)
    assert uid >= 1


def test_resolve_admin_fallback_on_db_connect_error(monkeypatch):
    """Martwa DB (psycopg2.OperationalError z poola) → fallback, nie crash.

    Prod 18-20.07: Neon quota-block → OperationalError przelatywał przez
    catch (OSError, ValueError, RuntimeError) i wywalał cały daily_agent."""
    import psycopg2

    import footstats.utils.db as db

    def _boom(*_a, **_k):
        raise psycopg2.OperationalError("connection failed")

    monkeypatch.setattr(db, "connect", _boom)
    assert resolve_admin_user_id(fallback=1) == 1


def test_fallback_po_bledzie_db_nie_jest_cache_owany():
    """G-du-7: fallback po błędzie DB nie może zostać zapamiętany na stałe."""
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
        assert resolve_admin_user_id() == 1       # fallback po błędzie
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
