"""Znaleziska Gemini z przeglądu modułu utils (docs/gemini_review.md, 2026-12-18)."""

import pytest

from footstats.utils.betting import oblicz_tip_correct
from footstats.utils.normalize import normalize_team_name, team_similarity


# G-utils-1: alias z prefiksem tożsamości ("TPS Turku") musi trafić przed zdjęciem prefiksu.
def test_alias_z_prefiksem_tozsamosci_trafia():
    assert normalize_team_name("TPS Turku") == normalize_team_name("Turku PS")
    assert team_similarity("TPS Turku", "Turku PS") == 1.0


def test_atletico_nie_myli_sie_z_realem():
    assert team_similarity("Atletico Madrid", "Real Madrid") < 0.6


# G-utils-2: OVER/UNDER spoza totalu goli → nierozliczalne, nie błędnie rozliczone.
@pytest.mark.parametrize("tip", [
    "OVER 8.5 CORNERS", "UNDER 4.5 KARTKI", "OVER 3.5 CARDS",
    "ARSENAL OVER 1.5", "1X OVER 1.5", "X2 UNDER 3.5",
])
def test_obcy_rynek_over_under_nierozliczalny(tip):
    assert oblicz_tip_correct(tip, "1-0") is None


@pytest.mark.parametrize("tip,wynik,oczek", [
    ("OVER 2.5", "2-1", 1), ("UNDER 2.5", "2-1", 0), ("OVER 2.5 GOLE", "1-1", 0),
    ("GOALS OVER 1.5", "1-1", 1), ("OVER 2.5 (Szansa: 60%)", "3-0", 1),
])
def test_total_goli_dalej_rozliczany(tip, wynik, oczek):
    assert oblicz_tip_correct(tip, wynik) == oczek


# G-utils-3: handicap z sufiksem pewności i nieznane kwalifikatory w nawiasie.
def test_handicap_z_sufiksem_szansy():
    assert oblicz_tip_correct("1 (-1.5) (Szansa: 65%)", "1-0") == 0
    assert oblicz_tip_correct("1 (-1.5) (Szansa: 65%)", "3-0") == 1


@pytest.mark.parametrize("tip", ["1 (DNB)", "1 (do zera)", "2 (awans)"])
def test_nieznany_kwalifikator_nierozliczalny(tip):
    assert oblicz_tip_correct(tip, "1-0") is None


# G-utils-4: półpauza w wyniku.
def test_wynik_z_polpauza():
    assert oblicz_tip_correct("OVER 2.5", "2\u20131") == 1


# G-utils-6: raport diagnostyczny liczy błędy w formacie loggera "[ERROR   ]".
def test_raport_liczy_bledy_z_formatu_loggera(tmp_path, monkeypatch):
    from footstats.utils import logging as fl
    plik = tmp_path / "footstats.log"
    plik.write_text(
        "2026-12-18 10:00:00 [ERROR   ] x: a\n2026-12-18 10:00:01 [CRITICAL] x: b\n"
        "2026-12-18 10:00:02 [INFO    ] x: c\n", encoding="utf-8")
    monkeypatch.setattr(fl, "LOG_FILE", plik)
    assert fl.raport_diagnostyczny()["log"]["bledy_total"] == 2


# G-utils-7: zablokowane zapytanie nie nabija licznika.
def test_blokada_budzetu_nie_nabija_licznika(tmp_path, monkeypatch):
    from footstats.utils import logging as fl
    plik = tmp_path / "af_budget.json"
    import json
    from datetime import date
    plik.write_text(json.dumps({"dzien": date.today().isoformat(), "uzyto": 99,
                                "historia": []}), encoding="utf-8")
    monkeypatch.setattr(fl, "katalog_cache", lambda _n: tmp_path)
    with pytest.raises(fl.BladBudzetu):
        fl.bezpieczny_budget_use("x", budget_daily=100, block_threshold=5)
    assert json.loads(plik.read_text(encoding="utf-8"))["uzyto"] == 99


# G-utils-5: rowna liczebnosc = swieze dane, nadpisuja (i odswiezaja ts).
def test_af_cache_rowna_liczebnosc_nadpisuje(monkeypatch):
    from footstats.utils import cache as c
    zapisane = {}
    monkeypatch.setattr(c, "_af_load_disk_cache", lambda: {"k": {"ts": "2000-01-01", "data": {}}})
    monkeypatch.setattr(c, "_af_save_disk_cache", lambda d: zapisane.update(d))
    c._af_cache_set("k", {"response": [{"s": "FT"}]}, {"response": [{"s": "NS"}]})
    assert zapisane["k"]["data"] == {"response": [{"s": "FT"}]}
    assert zapisane["k"]["ts"] != "2000-01-01"  # wygasly ts odswiezony
    c._af_cache_set("k", {"response": None}, {"response": [1]})  # bez TypeError


# G-utils-8: awaria Postgresa w czujniku nie wywraca wolajacego.
def test_agent_down_lapie_psycopg2(monkeypatch):
    import psycopg2
    from footstats.utils import db, telegram_notify as tn

    def _pada():
        raise psycopg2.OperationalError("server closed the connection")
    monkeypatch.setattr(db, "connect", _pada)
    assert tn.check_and_alert_agent_down() is False
    assert tn.check_and_alert_accuracy() is False


# G-utils-9: dane w HTML Telegrama escapowane.
def test_wynik_update_escapuje_html(monkeypatch):
    from footstats.utils import telegram_notify as tn
    wyslane = []
    monkeypatch.setattr(tn, "_send", lambda t, *a, **k: wyslane.append(t) or True)
    tn.send_wynik_update(1, "Brighton & Hove Albion", "BTTS & OVER 2.5", "2-1", 1)
    tn.send_alert("a<b", "x")
    assert "Brighton &amp; Hove" in wyslane[0] and "BTTS &amp; OVER" in wyslane[0]
    assert "a&lt;b" in wyslane[1]


# G-utils-10: jedna na wpol martwa conn w puli nie wywraca connect().
def test_conn_ponawia_po_polmartwej(monkeypatch):
    import psycopg2
    from footstats.utils import db

    class _Cur:
        def __init__(self, pada): self.pada = pada
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, _sql):
            if self.pada:
                raise psycopg2.OperationalError("SSL SYSCALL error")

    class _Raw:
        closed = 0
        def __init__(self, pada): self.pada = pada
        def cursor(self): return _Cur(self.pada)

    class _Pool:
        def __init__(self): self.kolejka = [_Raw(True), _Raw(False)]; self.oddane = []
        def getconn(self): return self.kolejka.pop(0)
        def putconn(self, raw, close=False): self.oddane.append((raw, close))

    pool = _Pool()
    monkeypatch.setattr(db, "_get_pool", lambda: pool)
    conn = db._Conn()
    assert conn._raw.pada is False
    assert pool.oddane and pool.oddane[0][1] is True


# Sourcery PR #148: rynek nie-golowy w nawiasie nie rozlicza sie jako total goli.
@pytest.mark.parametrize("tip", ["OVER 9.5 (rożne)", "UNDER 4.5 (kartki)", "OVER 2.5 (strzały celne)"])
def test_over_z_rynkiem_w_nawiasie_nierozliczony(tip):
    from footstats.utils.betting import oblicz_tip_correct
    assert oblicz_tip_correct(tip, "2-1") is None


def test_alert_zrodla_escapuje_nazwe(monkeypatch):
    from footstats.utils import telegram_notify as t
    wyslane = []
    monkeypatch.setattr(t, "send_alert", lambda tytul, tresc: wyslane.append(tresc))
    t.check_and_alert_source_down("<b>X", False, 0)
    assert "&lt;b&gt;X" in wyslane[0]
