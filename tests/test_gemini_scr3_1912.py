"""Znaleziska Gemini z przeglądu modułu scrapers-3 (docs/gemini_review.md, 2026-12-19)."""
import psycopg2


# G-scrapers-3-1: błąd bazy przy podbijaniu licznika prób nie wywraca rozliczania.
def test_licznik_prob_blad_bazy(monkeypatch):
    from footstats.core import backtest as bt
    from footstats.scrapers import results_updater as ru
    monkeypatch.setattr(ru, "_get_api_key", lambda: None)
    monkeypatch.setattr(bt, "init_db", lambda: None)
    monkeypatch.setattr(bt, "get_pending_results", lambda: [
        {"id": 1, "team_home": "A", "team_away": "B", "match_date": "2026-12-18"}])
    import footstats.scrapers.flashscore_results as fs
    monkeypatch.setattr(fs, "get_match_result", lambda *a, **k: None)

    def _boom(ids):
        raise psycopg2.OperationalError("lock timeout")
    monkeypatch.setattr(bt, "zwieksz_probe_rozliczenia", _boom)
    wynik = ru.update_pending(verbose=False)
    assert wynik["not_found"] == 1


# G-scrapers-3-2: HTTP 200 z "errors" zgłaszane bramce api-sports, wynik pusty.
def test_odpowiedz_af_errors(monkeypatch):
    from footstats.core import apisports_gate
    from footstats.scrapers import results_updater as ru
    zgl = []
    monkeypatch.setattr(apisports_gate, "zglos_odpowiedz", lambda d: zgl.append(d))
    assert ru._odpowiedz_af({"errors": {"access": "suspended"}, "response": [1]}, "x") == []
    assert zgl
    assert ru._odpowiedz_af({"errors": [], "response": [1]}, "x") == [1]
    assert ru._odpowiedz_af("html", "x") == []


# G-scrapers-3-3: znacznik ISO ze strefą nie rzuca TypeError.
def test_flashscore_data_ze_strefa(monkeypatch, tmp_path):
    from footstats.scrapers import flashscore_results as fs
    monkeypatch.setattr(fs, "CACHE_DIR", tmp_path)
    assert fs.get_match_result("A", "B", "2020-01-01T18:00:00Z") is None


# G-scrapers-3-3: niezapisywalny CACHE_DIR nie wywraca pobierania.
def test_flashscore_cache_read_only(monkeypatch, tmp_path):
    from footstats.scrapers import flashscore_results as fs

    class _Dir:
        def mkdir(self, *a, **k):
            raise PermissionError("read-only")
    monkeypatch.setattr(fs, "CACHE_DIR", _Dir())
    assert fs.get_match_result("A", "B", "2020-01-01") is None


# G-scrapers-3-4: znacznik z godziną dopasowuje datę z CSV; zła data = None.
def test_closing_odds_znacznik_z_godzina(monkeypatch):
    from footstats.scrapers import closing_odds as co
    csv = ("Div,Date,HomeTeam,AwayTeam,PSCH,PSCD,PSCA\n"
           "E0,18/12/2026,Arsenal,Chelsea,2.0,3.5,4.0\n")
    monkeypatch.setattr(co, "_csv_ligi", lambda kod, sezon: csv)
    wynik = co.kursy_zamkniecia("Arsenal", "Chelsea", "2026-12-18T20:00:00", kody_lig=["E0"])
    assert wynik is not None
    assert co.kursy_zamkniecia("Arsenal", "Chelsea", "zla", kody_lig=["E0"]) is None


# G-scrapers-3-8: puste standings nie rzuca IndexError.
def test_tabela_puste_standings(monkeypatch):
    from footstats.scrapers.football_data import APIClient
    k = APIClient("x")
    monkeypatch.setattr(k, "get", lambda *a, **kw: {"standings": []})
    assert k.tabela("PL") is None
