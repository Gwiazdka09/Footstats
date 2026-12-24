"""Alarmy KONCOWE: czy produkcja liczy to, co mierzymy — nie tylko czy cos powstaje.

`pipeline-health` pytal dotad o trzy rzeczy: czy przybywa predykcji, czy
rozliczenia nadazaja, czy draft zyje. Wszystkie trzy swiecily zielono, kiedy:

    * Poisson liczyl 28% ocen, reszte fallback Bzzoiro (do 10.09);
    * `model_log.lambda_h` byla pusta w 1231 z 1231 wierszy (do 10.09);
    * team-news byl martwy na trzech poziomach (do 07.09);
    * CLV nie powstalo ANI RAZU w historii projektu (do 07.09), a Over/Under
      nie dostawal kursu zamkniecia nigdy (do 10.09).

Kazda z tych awarii miala zielone testy jednostkowe. Decyzja 10.09: zamiast
kolejnych testow — alarm na SKUTEK w bazie produkcyjnej.

Progi sa CELOWO niskie: alarm ma lapac zapasc, nie wahanie dnia. Szum zabija
alarm tak samo skutecznie jak cisza (111 ostrzezen na godzine z 07.09).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from footstats.core import alarmy_jakosci as aj


class _Kursor:
    def __init__(self, row):
        self._row = row

    def fetchone(self):
        return self._row

    def fetchall(self):
        return self._row


class _Conn:
    """Atrapa: odpowiedz wybierana po fragmencie SQL."""

    def __init__(self, oceny_24h=None, oceny_72h=None, clv=None, kluby=()):
        self.oceny_24h = oceny_24h or {"n": 40, "pois": 16, "pois_lambda": 16}
        self.oceny_72h = {"pois": 16, "z_dcmle": 16, "z_kursy": 30,
                          **(oceny_72h or {"n": 120, "tn": 9})}
        self.clv = clv or {"mapowalne": 30, "z_clv": 6}
        self.kluby = [{"klub": k, "league": "Premier League"} for k in kluby]
        self.zapytania: list[tuple[str, tuple]] = []

    def execute(self, sql, params=()):
        plaski = " ".join(sql.split())
        self.zapytania.append((plaski, params))
        if "coupons" in plaski:
            return _Kursor(self.clv)
        if "14 days" in plaski:
            return _Kursor(self.kluby)
        if "72 hours" in plaski:
            return _Kursor(self.oceny_72h)
        return _Kursor(self.oceny_24h)


def test_zdrowy_stan_milczy():
    powody, metryki = aj.sprawdz_jakosc(_Conn())
    assert powody == []
    assert metryki["pokrycie_poissona"] == pytest.approx(0.40)
    assert metryki["clv_z_kursem"] == 6


# ── pokrycie Poissona ───────────────────────────────────────────────────────

def test_zapasc_poissona_alarmuje():
    powody, _ = aj.sprawdz_jakosc(_Conn(oceny_24h={"n": 40, "pois": 4, "pois_lambda": 4}))
    assert any("Poisson" in p and "10%" in p for p in powody), powody


def test_mala_proba_nie_alarmuje():
    """Przerwa reprezentacyjna: 8 ocen, 0 z Poissona — to nie awaria."""
    powody, _ = aj.sprawdz_jakosc(_Conn(oceny_24h={"n": 8, "pois": 0, "pois_lambda": 0}))
    assert not any("Poisson" in p for p in powody)


# ── kluby nierozpoznane w historii ──────────────────────────────────────────

def test_wiele_nierozpoznanych_klubow_alarmuje_z_nazwami():
    kluby = ["Brighton & Hove Albion", "Oxford United", "Peterborough United",
             "Plymouth Argyle", "Queens Park Rangers", "SSC Napoli"]
    powody, metryki = aj.sprawdz_jakosc(_Conn(kluby=kluby))
    assert any("nie rozpoznaje 6 klubów" in p and "SSC Napoli" in p for p in powody), powody
    assert len(metryki["nierozpoznane_kluby"]) == 6


def test_pojedyncze_nierozpoznane_kluby_sa_tylko_w_metryce():
    """Baraże i drugie drużyny nie mają historii i mieć nie będą."""
    powody, metryki = aj.sprawdz_jakosc(_Conn(kluby=["Celta Fortuna", "Odds BK"]))
    assert powody == []
    assert metryki["nierozpoznane_kluby"][0] == "Celta Fortuna (Premier League)"


def test_kontrola_klubow_pyta_tylko_o_ligi_z_datasetu():
    """Puchary i ligi bez historii nigdy nie dostaną Poissona, więc wyłyby stale."""
    conn = _Conn()
    aj.sprawdz_jakosc(conn)
    ligi = next(p for s, p in conn.zapytania if "14 days" in s)[-1]
    # Dokładna pisownia z `model_log`: SQL porównuje bez usuwania akcentów.
    assert {"Stoiximan Super League", "Premier League", "Segunda División",
            "Trendyol Super Lig"} <= set(ligi)
    assert not {"Botola Pro", "Copa del Rey", "", "?"} & set(ligi)


# ── λ w dzienniku ───────────────────────────────────────────────────────────

def test_lambda_znika_z_dziennika_alarmuje():
    powody, _ = aj.sprawdz_jakosc(_Conn(oceny_24h={"n": 40, "pois": 15, "pois_lambda": 0}))
    assert any("λ" in p for p in powody), powody


def test_lambda_przy_malej_liczbie_poissona_milczy():
    powody, _ = aj.sprawdz_jakosc(_Conn(oceny_24h={"n": 40, "pois": 9, "pois_lambda": 0}))
    assert not any("λ" in p for p in powody)


# ── team-news ───────────────────────────────────────────────────────────────

def test_team_news_martwy_trzy_dni_alarmuje(monkeypatch):
    monkeypatch.setenv("FOOTSTATS_TEAM_NEWS", "1")
    powody, _ = aj.sprawdz_jakosc(_Conn(oceny_72h={"n": 120, "tn": 0}))
    assert any("team-news" in p for p in powody), powody


def test_team_news_przy_malej_probie_milczy(monkeypatch):
    monkeypatch.setenv("FOOTSTATS_TEAM_NEWS", "1")
    powody, _ = aj.sprawdz_jakosc(_Conn(oceny_72h={"n": 20, "tn": 0}))
    assert not any("team-news" in p for p in powody)


@pytest.mark.parametrize("wartosc", [None, "0"])
def test_team_news_wylaczony_flaga_milczy(monkeypatch, wartosc):
    """Wyłączony kanał nie jest awarią: 01.12 FotMob postawił Turnstile i jedynym
    uczciwym ruchem było zgasić flagę. Alarm, który wtedy wyje codziennie,
    zagłusza te, które coś znaczą."""
    if wartosc is None:
        monkeypatch.delenv("FOOTSTATS_TEAM_NEWS", raising=False)
    else:
        monkeypatch.setenv("FOOTSTATS_TEAM_NEWS", wartosc)
    powody, metryki = aj.sprawdz_jakosc(_Conn(oceny_72h={"n": 120, "tn": 0}))
    assert not any("team-news" in p for p in powody)
    assert metryki["team_news_wlaczony"] is False


def test_flaga_team_news_ta_sama_co_w_potoku():
    from footstats.core.daily_phases import FLAGA_TEAM_NEWS

    assert aj.FLAGA_TEAM_NEWS == FLAGA_TEAM_NEWS


# ── CLV ─────────────────────────────────────────────────────────────────────

def test_clv_martwe_alarmuje():
    powody, _ = aj.sprawdz_jakosc(_Conn(clv={"mapowalne": 30, "z_clv": 0}))
    assert any("CLV" in p for p in powody), powody


@pytest.mark.parametrize("clv", [{"mapowalne": 10, "z_clv": 0}, {"mapowalne": 30, "z_clv": 1}])
def test_clv_mala_proba_albo_zywe_milczy(clv):
    powody, _ = aj.sprawdz_jakosc(_Conn(clv=clv))
    assert not any("CLV" in p for p in powody)


def test_clv_liczy_tylko_typy_z_cena_w_csv():
    """BTTS czy podwojna szansa nigdy nie dostana kursu — nie moga zanizac proporcji."""
    conn = _Conn()
    aj.sprawdz_jakosc(conn)
    [(sql, params)] = [(s, p) for s, p in conn.zapytania if "coupons" in s]
    typy = set(params[0])
    assert {"1", "X", "2", "OVER 2.5", "UNDER 2.5"} <= typy
    assert "BTTS" not in typy


# ── odpornosc ───────────────────────────────────────────────────────────────

def test_brak_kolumn_w_wierszu_nie_wybucha():
    """Wiersz bez oczekiwanych kluczy (np. atrapa innego testu) = zero, nie KeyError."""
    class _Pusta(_Conn):
        def execute(self, sql, params=()):
            return _Kursor([] if "14 days" in sql else {"cos_innego": 1})

    powody, metryki = aj.sprawdz_jakosc(_Pusta())
    # Zero ocen to od 05.11 osobny alarm — ale TYLKO on, reszta milczy.
    assert len(powody) == 1 and "zero nowych ocen" in powody[0]
    assert metryki["oceny_24h"] == 0


def test_sql_bez_znaku_zapytania_poza_parametrami_i_bez_procentow():
    """`utils.db._Conn._fix` zamienia KAZDE `?` na `%s`, a `%` psuje formatowanie
    psycopg2 — operator jsonb `?` albo LIKE '%x%' wysadzilyby zapytanie na prod."""
    conn = _Conn()
    aj.sprawdz_jakosc(conn)
    for sql, params in conn.zapytania:
        assert sql.count("?") == len(params), sql
        assert "%" not in sql, sql


def test_pipeline_health_wola_kontrole_jakosci():
    zrodlo = Path("src/footstats/api/routes/status.py").read_text(encoding="utf-8")
    kod = "\n".join(l for l in zrodlo.splitlines() if not l.lstrip().startswith("#"))
    assert "sprawdz_jakosc(" in kod


def test_martwy_cien_alarmuje_z_nazwa():
    powody, _ = aj.sprawdz_jakosc(_Conn(
        oceny_72h={"n": 120, "tn": 9, "z_dcmle": 0}))
    assert any("DC-MLE" in p and "kursy" not in p for p in powody), powody


def test_cien_przy_malej_liczbie_poissona_milczy():
    powody, _ = aj.sprawdz_jakosc(_Conn(
        oceny_72h={"n": 40, "tn": 9, "pois": 9, "z_dcmle": 0, "z_kursy": 0}))
    assert not any("cień" in p for p in powody)
