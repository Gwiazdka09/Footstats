"""Cache odpowiedzi API sprawdzany przez prawdziwy endpoint, nie przez sam dekorator."""
import pytest
from fastapi.testclient import TestClient

from footstats.api.auth import require_auth
from footstats.api.main import app
from footstats.api.routes import coupons
from footstats.core.response_cache import clear_response_cache


@pytest.fixture
def mecze(monkeypatch):
    """Klient z atrapą predykcji; `stan` pozwala zmienić konto i liczy odczyty."""
    stan = {"user": 1, "odczyty": 0}

    def _predykcje(*a, **k):
        stan["odczyty"] += 1
        return []

    monkeypatch.setattr(coupons, "_fetch_predictions", _predykcje)
    monkeypatch.setattr(coupons, "_MATCHES_CACHE", {})
    monkeypatch.setitem(app.dependency_overrides, require_auth, lambda: stan["user"])
    clear_response_cache()
    klient = TestClient(app)
    yield lambda: klient.get("/api/matches/today"), stan
    clear_response_cache()


def test_odpowiedz_nie_zostaje_w_przegladarce(mecze):
    pobierz, _ = mecze
    odp = pobierz()
    assert odp.status_code == 200
    assert odp.headers["cache-control"] == "private, no-store"


def test_drugie_pytanie_tego_samego_konta_idzie_z_cache(mecze):
    pobierz, stan = mecze
    pobierz()
    po_pierwszym = stan["odczyty"]
    assert po_pierwszym > 0
    pobierz()
    assert stan["odczyty"] == po_pierwszym


def test_drugie_konto_nie_dostaje_odpowiedzi_pierwszego(mecze):
    pobierz, stan = mecze
    pobierz()
    po_pierwszym = stan["odczyty"]
    stan["user"] = 2
    pobierz()
    assert stan["odczyty"] > po_pierwszym
