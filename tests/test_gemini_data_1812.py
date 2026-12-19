"""Znaleziska Gemini z przeglądu modułu data (docs/gemini_review.md, 2026-12-18)."""
import os
import time

import pandas as pd


# G-data-1: HTTP 200 z niepustym "errors" (limit/zawieszenie) = nieudane zapytanie (None).
def test_statystyki_z_errors_to_none(monkeypatch):
    from footstats.scrapers import results_updater as ru

    class _R:
        headers = {}
        def raise_for_status(self): pass
        def json(self): return {"errors": {"rateLimit": "Too many requests"}, "response": []}

    monkeypatch.setattr(ru.requests, "get", lambda *a, **k: _R())
    surowe, _ = ru._fetch_statystyki_surowe("klucz", 123)
    assert surowe is None


# G-data-2: statystyki AF zapisane pod starą pisownią trafiają po ujednoliceniu nazw.
def test_scal_statystyki_po_rozszczepieniu(monkeypatch):
    from footstats.data import af_stats, rozszczepienia
    af = pd.DataFrame([{"date": "2024-01-01", "league": "ARG", "home": "Colon Santa FE",
                        "away": "Boca", "hs": 10, "as_": 5, "hst": 4, "ast": 2,
                        "xg_home": None, "xg_away": None, "af_fixture_id": 1,
                        "status": "ok", "pobrano": "2024-01-02"}])
    monkeypatch.setattr(af_stats, "wczytaj_af_stats", lambda *a, **k: af)
    monkeypatch.setattr(rozszczepienia, "wczytaj_mape",
                        lambda: {("ARG", "Colon Santa FE"): "Colon Santa Fe"})
    df = pd.DataFrame([{"date": pd.Timestamp("2024-01-01"), "league": "ARG",
                        "home": "Colon Santa Fe", "away": "Boca",
                        "hs": None, "as_": None, "hst": None, "ast": None}])
    out = af_stats.scal_statystyki(df)
    assert out.loc[0, "hst"] == 4


# G-data-3: cofnięcie max(date) ligi i zniknięcie pilnowanej kolumny to regresja.
def test_regresja_cofniecia_daty_i_znikniecia_kolumny():
    from footstats.data import historical_loader as hl
    kol = hl._KOLUMNY_PILNOWANE[0]
    daty = pd.date_range("2015-01-01", periods=200, freq="7D")
    stary = pd.DataFrame({"league": "E0", "date": daty, kol: 1.5})
    nowy = stary.iloc[:-5].drop(columns=[kol])
    problemy = hl.regresje_datasetu(stary, nowy)
    assert any("ostatni mecz" in p for p in problemy)
    assert any(kol in p for p in problemy)


# G-data-4: ścieżka af_stats idzie za CACHE_DIR podmienionym w teście.
def test_sciezka_af_stats_poznie_wiazana(monkeypatch, tmp_path):
    from footstats.data import af_stats, historical_loader as hl
    monkeypatch.setattr(hl, "CACHE_DIR", tmp_path)
    assert af_stats.sciezka_af_stats() == tmp_path / "af_stats.parquet"


# G-data-8: wiek cache liczony bez przesunięcia strefy.
def test_wiek_pliku_bez_strefy(tmp_path):
    from footstats.data import historical_loader as hl
    f = tmp_path / "x.csv"
    f.write_text("a")
    os.utime(f, (time.time() - 3600, time.time() - 3600))
    assert abs(hl._wiek_pliku_h(f) - 1.0) < 0.05


# G-data-9: pisownia różniąca się wielkością liter scalana mimo zachodzących zakresów.
def test_rozszczepienie_wielkosc_liter_przy_zachodzacych_zakresach():
    from footstats.data.rozszczepienia import wykryj_rozszczepienia
    dane = pd.DataFrame({
        "league": ["ARG"] * 3, "season": ["2024"] * 3,
        "date": pd.to_datetime(["2024-01-01", "2024-02-01", "2024-03-01"]),
        "home": ["Colon Santa Fe", "Colon Santa FE", "Colon Santa Fe"],
        "away": ["A", "B", "C"],
    })
    wynik = wykryj_rozszczepienia(dane)
    assert {"liga": "ARG", "stara": "Colon Santa FE", "nowa": "Colon Santa Fe"} in wynik


# Sourcery #149: blokada konta w HTTP 200 "errors" zatrzaskuje bramke api-sports.
def test_statystyki_errors_blokady_zglaszaja_bramce(monkeypatch):
    from footstats.core import apisports_gate
    from footstats.scrapers import results_updater as ru
    zgloszone = []
    monkeypatch.setattr(apisports_gate, "zglos_odpowiedz", lambda d: zgloszone.append(d))

    class _R:
        headers = {}
        def raise_for_status(self): pass
        def json(self): return {"errors": {"access": "Your account is suspended"}}

    monkeypatch.setattr(ru.requests, "get", lambda *a, **k: _R())
    ru._fetch_statystyki_surowe("klucz", 1)
    assert zgloszone and zgloszone[0]["errors"]


# Sourcery #149: nieudana odpowiedz z limitem <= rezerwy tez zatrzymuje backfill.
def test_backfill_rezerwa_takze_po_nieudanym_zapytaniu(tmp_path):
    from footstats.data import af_backfill as ab
    pary = [ab.Para(date=pd.Timestamp("2026-08-01") + pd.Timedelta(days=i),
                    league="L", home=f"D{i}", away=f"G{i}", af_fixture_id=10 + i,
                    af_home=f"D{i}", af_away=f"G{i}") for i in range(5)]
    wynik = ab.backfill(pary, pobierz=lambda k, f: (None, ab.REZERWA_POTOKU - 1),
                        api_key="k", sciezka=tmp_path / "a.parquet", budzet=100)
    assert wynik["powod_stopu"] == "rezerwa_potoku"
    assert wynik["pobrane"] == 1


# Sourcery #149: cache o nieoczekiwanym ksztalcie nie wywraca odczytu.
def test_context_cache_zly_ksztalt(monkeypatch, tmp_path):
    from footstats.data import context_scraper as cs
    plik = tmp_path / "c.json"
    plik.write_text('{"timestamp": null}', encoding="utf-8")
    monkeypatch.setattr(cs, "_get_cache_path", lambda h, a: plik)
    assert cs._load_cache("A", "B") is None


# Sourcery #149: pusty wiersz pod nowa nazwa nie wypycha przemianowanego wiersza ze statystykami.
def test_scal_statystyki_pusty_dubel_nie_wypycha_danych(monkeypatch):
    from footstats.data import af_stats, rozszczepienia
    baza = {"date": "2024-01-01", "league": "ARG", "away": "Boca", "xg_home": None,
            "xg_away": None, "af_fixture_id": 1, "status": "ok", "pobrano": "2024-01-02"}
    af = pd.DataFrame([
        {**baza, "home": "Colon Santa FE", "hs": 10, "as_": 5, "hst": 4, "ast": 2},
        {**baza, "home": "Colon Santa Fe", "hs": None, "as_": None, "hst": None,
         "ast": None, "status": "brak_statystyk"},
    ])
    monkeypatch.setattr(af_stats, "wczytaj_af_stats", lambda *a, **k: af)
    monkeypatch.setattr(rozszczepienia, "wczytaj_mape",
                        lambda: {("ARG", "Colon Santa FE"): "Colon Santa Fe"})
    df = pd.DataFrame([{"date": pd.Timestamp("2024-01-01"), "league": "ARG",
                        "home": "Colon Santa Fe", "away": "Boca",
                        "hs": None, "as_": None, "hst": None, "ast": None}])
    assert af_stats.scal_statystyki(df).loc[0, "hst"] == 4
