"""Regresje z przeglądu modułu `api` (G-api-1..6): statusy, cache, granice wejścia, e-mail."""
from __future__ import annotations

import inspect
import math

import pytest
from fastapi import HTTPException

import footstats.api.auth as auth
import footstats.api.routes.bankroll as br
import footstats.api.routes.coupons as cr
import footstats.api.routes.settings as st
import footstats.core.response_cache as rc


class _Wynik:
    def __init__(self, wiersze: list[dict]) -> None:
        self._wiersze = wiersze

    def fetchall(self) -> list[dict]:
        return self._wiersze

    def fetchone(self) -> dict | None:
        return self._wiersze[0] if self._wiersze else None


class _Baza:
    """Atrapa połączenia: odpowiada po fragmencie SQL i notuje zapytania."""

    def __init__(self, odpowiedzi: dict[str, list[dict]] | None = None) -> None:
        self.odpowiedzi = odpowiedzi or {}
        self.zapytania: list[tuple[str, tuple]] = []

    def execute(self, sql: str, params: tuple = ()) -> _Wynik:
        self.zapytania.append((" ".join(sql.split()), tuple(params)))
        for fragment, wiersze in self.odpowiedzi.items():
            if fragment in sql:
                return _Wynik(wiersze)
        return _Wynik([])

    def __enter__(self) -> "_Baza":
        return self

    def __exit__(self, *_) -> bool:
        return False


@pytest.fixture(autouse=True)
def _czysty_cache():
    rc.clear_response_cache()
    yield
    rc.clear_response_cache()


# ── G-api-1: statusy i seria ────────────────────────────────────────────────

def _grupa(status: str, cnt: int, stake: float, ret: float) -> dict:
    return {"cnt": cnt, "total_stake": stake, "total_return": ret,
            "kupon_type": "manual", "status": status}


def test_podsumowanie_liczy_won_i_lost_a_otwarte_nie_psuja_roi(monkeypatch) -> None:
    baza = _Baza({
        "GROUP BY": [_grupa("WON", 2, 20.0, 50.0), _grupa("LOST", 1, 10.0, 0.0),
                     _grupa("ACTIVE", 1, 100.0, 0.0)],
        "LIMIT 20": [{"status": "WON"}, {"status": "LOST"}, {"status": "WON"}, {"status": "WON"}],
    })
    monkeypatch.setattr(cr, "_connect", lambda: baza)

    wynik = cr.get_coupon_summary.__wrapped__(days=30, user_id=1)

    assert (wynik["win_count"], wynik["loss_count"]) == (2, 1)
    assert wynik["total_return"] == 50.0
    assert wynik["roi_percent"] == pytest.approx(66.7)
    assert wynik["streak"] == {"current": 1, "max": 2}


@pytest.mark.parametrize(("statusy", "oczekiwane"), [
    ([], {"current": 0, "max": 0}),
    (["WON", "WON"], {"current": 2, "max": 2}),
    (["LOST", "WON", "WON"], {"current": 0, "max": 2}),
    (["WIN", "LOSE", "WON"], {"current": 1, "max": 1}),
])
def test_seria_liczona_od_najnowszego(statusy: list[str], oczekiwane: dict) -> None:
    assert cr._serie_wygranych(statusy) == oczekiwane


# ── G-api-2: parametry publicznych endpointów ───────────────────────────────

def test_ranking_z_innym_limitem_nie_trafia_w_cudzy_cache(monkeypatch) -> None:
    baza = _Baza()
    monkeypatch.setattr(cr, "_connect", lambda: baza)
    cr.get_leaderboard(min_coupons=999, limit=1, sort="win_rate", days=0)
    odp = cr.get_leaderboard(min_coupons=2, limit=20, sort="win_rate", days=0)
    assert odp.headers["X-Cache"] == "MISS"


@pytest.mark.parametrize("sciezka", [
    "/api/leaderboard?limit=0", "/api/leaderboard?limit=-1", "/api/leaderboard?min_coupons=9999",
    "/api/leaderboard?days=99999999", "/api/leaderboard/ktos/coupons?limit=0",
])
def test_parametry_poza_zakresem_daja_422(sciezka: str) -> None:
    from fastapi.testclient import TestClient

    from footstats.api.main import app

    assert TestClient(app).get(sciezka).status_code == 422


# ── G-api-3: kreator ma te same granice co wpis ręczny, saldo pod blokadą ───

def _zadanie(**nadpisz) -> cr.PlaceCouponRequest:
    noga = {"match_id": 1, "home": "Legia", "away": "Lech", "tip": "1", "odds": 1.5, "win_prob": 60}
    ile = nadpisz.pop("ile", 1)
    return cr.PlaceCouponRequest(selections=[{**noga, **nadpisz}] * ile, stake_pln=10.0)


@pytest.mark.parametrize("nadpisz", [
    {"ile": cr._MAX_NOG_KUPONU + 1, "odds": 1.01}, {"home": "x" * (cr._MAX_TEXT_LEN + 1)},
    {"away": "x" * (cr._MAX_TEXT_LEN + 1)}, {"tip": "x" * (cr._MAX_TEXT_LEN + 1)}, {"home": " "},
])
def test_kreator_odrzuca_za_duzy_kupon_przed_baza(monkeypatch, nadpisz: dict) -> None:
    monkeypatch.setattr(cr, "_connect", lambda: pytest.fail("zapytanie do bazy przed walidacją"))
    with pytest.raises(HTTPException) as blad:
        cr.place_coupon(_zadanie(**nadpisz), user_id=1)
    assert blad.value.status_code == 400


def test_kreator_blokuje_wiersz_salda(monkeypatch) -> None:
    baza = _Baza({"SELECT balance": [{"balance": 100.0}], "INSERT INTO coupons": [{"id": 1}]})
    monkeypatch.setattr(cr, "_connect", lambda: baza)
    cr.place_coupon(_zadanie(), user_id=1)
    assert baza.zapytania[0][0].endswith("FOR UPDATE")


# ── G-api-4: saldo musi być skończoną liczbą ────────────────────────────────

@pytest.mark.parametrize("saldo", [math.nan, math.inf, -math.inf, -1.0, 10_000_001.0])
def test_bankroll_odrzuca_zle_saldo(monkeypatch, saldo: float) -> None:
    monkeypatch.setattr(br, "_connect", lambda: pytest.fail("zapis złego salda"))
    with pytest.raises(HTTPException) as blad:
        br.update_bankroll(br.BankrollUpdate(balance=saldo), user_id=1)
    assert blad.value.status_code == 400


def test_kupon_przy_saldzie_nan_w_bazie_odrzucony(monkeypatch) -> None:
    baza = _Baza({"SELECT balance": [{"balance": math.nan}]})
    monkeypatch.setattr(cr, "_connect", lambda: baza)
    with pytest.raises(HTTPException) as blad:
        cr.place_coupon(_zadanie(), user_id=1)
    assert blad.value.status_code == 400


# ── G-api-5: zapis ustawień widać od razu ───────────────────────────────────

def test_zapis_ustawien_uniewaznia_cache(monkeypatch) -> None:
    monkeypatch.setattr(st, "_connect", lambda: _Baza())
    st.get_settings(user_id=1)
    assert st.get_settings(user_id=1).headers["X-Cache"] == "HIT"
    st.update_settings(st.SettingsUpdate(kelly_fraction=5), user_id=1)
    assert st.get_settings(user_id=1).headers["X-Cache"] == "MISS"


def test_przegladarka_nie_przechowuje_odpowiedzi_konta(monkeypatch) -> None:
    monkeypatch.setattr(st, "_connect", lambda: _Baza())
    for odp in (st.get_settings(user_id=1), st.get_settings(user_id=1)):
        assert "no-store" in odp.headers["Cache-Control"]
        assert "max-age" not in odp.headers["Cache-Control"]


# ── G-api-6: e-mail bez względu na wielkość liter i spacje ──────────────────

def test_email_normalizowany_przy_szukaniu_konta(monkeypatch) -> None:
    baza = _Baza({"FROM users": [{"id": 1, "username": "jan"}]})
    monkeypatch.setattr("footstats.utils.db.connect", lambda: baza)
    auth.get_user_by_email(" Jan@Example.com ")
    sql, params = baza.zapytania[0]
    assert "LOWER(email)" in sql and params == ("jan@example.com",)


def test_reset_hasla_przyjmuje_adres_ze_spacja_i_wielka_litera() -> None:
    assert auth.ForgotPasswordRequest(email=" Jan@Example.com ").email == "jan@example.com"


def test_domyslne_wartosci_parametrow_to_zwykle_liczby() -> None:
    """`Annotated`, nie `= Query(...)`: funkcje bywają wołane wprost, poza FastAPI."""
    for funkcja in (cr.get_coupons, cr.get_leaderboard, cr.get_user_shared_coupons,
                    br.get_bankroll_history):
        assert type(inspect.signature(funkcja).parameters["limit"].default) is int
