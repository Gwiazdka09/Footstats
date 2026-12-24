"""test_cloud_draft.py — lite draft System (dry-run default, requests-only, graceful)."""
from __future__ import annotations

import footstats.core.cloud_draft as cd
from footstats.scrapers.bzzoiro import ENV_BZZOIRO


class _ClientOK:
    def __init__(self, klucz):
        pass

    def waliduj(self):
        return (True, "ok")


class _ClientDown:
    def __init__(self, klucz):
        pass

    def waliduj(self):
        return (False, "503")


_WYNIKI = [
    {"gospodarz": "A", "goscie": "B", "liga": "ENG", "data": "2099-08-01", "odds": {"1": 1.8}},
    {"gospodarz": "C", "goscie": "D", "liga": "ITA", "data": "2099-08-01", "odds": {"2": 2.1}},
]


def _patch_pipeline(monkeypatch, build_counter=None):
    monkeypatch.setenv(ENV_BZZOIRO, "fake-key")
    monkeypatch.setattr("footstats.scrapers.bzzoiro.BzzoiroClient", _ClientOK)
    monkeypatch.setattr("footstats.core.quick_picks.szybkie_pewniaczki_2dni",
                        lambda klient, prog, godziny, cien=True: list(_WYNIKI))
    monkeypatch.setattr("footstats.core.daily_filters._pre_filtruj_ligi", lambda w: list(w))
    monkeypatch.setattr("footstats.core.system_paper.najlepszy_typ", lambda w: (60.0, "1", 1.8))
    monkeypatch.setattr(cd, "_wykryj_model_source", lambda: "poisson-dc")
    monkeypatch.setattr(cd, "_swiezosc_danych_system",
                        lambda: {"stale_days": 0, "stale": False})
    if build_counter is not None:
        def _fake_build(*a, **k):
            build_counter["n"] += 1
            return 2
        monkeypatch.setattr("footstats.core.system_paper.build_single_leg_coupons", _fake_build)


def test_dry_run_nie_pisze_do_neon(monkeypatch):
    cnt = {"n": 0}
    _patch_pipeline(monkeypatch, cnt)
    r = cd.generuj_system_draft(dni=2, dry_run=True)
    assert r["ok"] and r["dry_run"] is True
    assert r["candidates"] == 2 and r["would_create"] == 2
    assert r["model_source"] == "poisson-dc"
    assert cnt["n"] == 0  # build_single_leg_coupons NIE wołane w dry-run


def test_live_pisze_przez_build(monkeypatch):
    cnt = {"n": 0}
    _patch_pipeline(monkeypatch, cnt)
    r = cd.generuj_system_draft(dni=2, dry_run=False)
    assert r["ok"] and r["dry_run"] is False
    assert r["created"] == 2 and cnt["n"] == 1


class _FallbackDown:
    """Fallback fixtures nieaktywny (brak klucza AF) — nie rusza sieci."""

    def __init__(self, *a, **k):
        self._valid = False

    def waliduj(self):
        return (False, "brak klucza APISPORTS_KEY — fallback nieaktywny")


def test_brak_klucza_graceful(monkeypatch):
    """Brak Bzzoiro I martwy fallback → uczciwy błąd z obiema przyczynami."""
    monkeypatch.delenv(ENV_BZZOIRO, raising=False)
    monkeypatch.setattr("footstats.scrapers.fixtures_fallback.FixturesFallbackClient",
                        _FallbackDown)
    r = cd.generuj_system_draft(dry_run=True)
    assert r["ok"] is False
    assert "BZZOIRO" in r["error"] and "fallback" in r["error"].lower()


def test_bzzoiro_down_graceful(monkeypatch):
    """Bzzoiro 503 I martwy fallback → błąd. (Żywy fallback: test_fixtures_fallback.py)"""
    monkeypatch.setenv(ENV_BZZOIRO, "fake-key")
    monkeypatch.setattr("footstats.scrapers.bzzoiro.BzzoiroClient", _ClientDown)
    monkeypatch.setattr("footstats.scrapers.fixtures_fallback.FixturesFallbackClient",
                        _FallbackDown)
    r = cd.generuj_system_draft(dry_run=True)
    assert r["ok"] is False and "niedost" in r["error"].lower()


def test_model_source_default_z_danymi_to_poisson(monkeypatch, tmp_path):
    """Default (env unset = ON) + dane → poisson-dc."""
    import pandas as pd
    monkeypatch.delenv("QUICK_PICKS_USE_POISSON_CACHE", raising=False)
    plik = tmp_path / "d.parquet"
    pd.DataFrame({"date": [pd.Timestamp("2026-12-01")]}).to_parquet(plik)
    monkeypatch.setattr("footstats.data.historical_loader.sciezka_pelnego", lambda: plik)
    assert cd._wykryj_model_source() == "poisson-dc"


def test_model_source_escape_hatch_off_to_bzzoiro(monkeypatch, tmp_path):
    """Escape-hatch =0 → bzzoiro-ml (Poisson wyłączony świadomie), nawet z danymi."""
    import pandas as pd
    monkeypatch.setenv("QUICK_PICKS_USE_POISSON_CACHE", "0")
    plik = tmp_path / "d.parquet"
    pd.DataFrame({"date": [pd.Timestamp("2026-12-01")]}).to_parquet(plik)
    monkeypatch.setattr("footstats.data.historical_loader.sciezka_pelnego", lambda: plik)
    assert cd._wykryj_model_source() == "bzzoiro-ml"


def test_model_source_brak_danych_to_bzzoiro(monkeypatch, tmp_path):
    """Brak parquet → bzzoiro-ml mimo default ON."""
    monkeypatch.delenv("QUICK_PICKS_USE_POISSON_CACHE", raising=False)
    monkeypatch.setattr("footstats.data.historical_loader.sciezka_pelnego",
                        lambda: tmp_path / "brak.parquet")
    assert cd._wykryj_model_source() == "bzzoiro-ml"


def test_schema_mismatch_bug_i_adapter_fix():
    """Regresja: angielski schemat load_cached NIE przechodzi waliduj_df_wyniki (=bug,
    Poisson pomijany), a po adapt_to_prod_schema przechodzi (=fix QUICK_PICKS_USE_POISSON_CACHE)."""
    import pandas as pd
    from footstats.utils.logging import waliduj_df_wyniki
    from footstats.core.wf_harness import adapt_to_prod_schema

    eng = pd.DataFrame({
        "home": ["A", "C"], "away": ["B", "D"], "hg": [1, 2], "ag": [0, 2],
        "date": pd.to_datetime(["2024-01-01", "2024-01-02"]),
    })
    assert waliduj_df_wyniki(eng, "eng") is False          # BUG: schemat angielski odrzucony
    assert waliduj_df_wyniki(adapt_to_prod_schema(eng), "pl") is True  # FIX: po adaptacji OK


def test_wyjatek_nie_rzuca(monkeypatch):
    monkeypatch.setenv(ENV_BZZOIRO, "fake-key")
    monkeypatch.setattr("footstats.scrapers.bzzoiro.BzzoiroClient", _ClientOK)

    def _boom(*a, **k):
        raise RuntimeError("API padło")
    monkeypatch.setattr("footstats.core.quick_picks.szybkie_pewniaczki_2dni", _boom)
    monkeypatch.setattr(cd, "_wykryj_model_source", lambda: "bzzoiro-ml")
    r = cd.generuj_system_draft(dry_run=True)
    assert r["ok"] is False and "API padło" in r["error"]


# --- freshness sygnał (observability cloud-draft) ---

class _ConnRow:
    """Fake connect: execute().fetchone() → {"last": ...}."""
    def __init__(self, last):
        self._last = last

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, *a, **k):
        return self

    def fetchone(self):
        return {"last": self._last}


def test_swiezosc_brak_kuponu_to_stale(monkeypatch):
    monkeypatch.setattr("footstats.utils.db.connect", lambda: _ConnRow(None))
    r = cd._swiezosc_danych_system()
    assert r["stale"] is True and r["stale_days"] is None


def test_swiezosc_blad_db_graceful(monkeypatch):
    def _boom():
        raise RuntimeError("neon down")
    monkeypatch.setattr("footstats.utils.db.connect", _boom)
    assert cd._swiezosc_danych_system()["stale"] is None   # graceful, nie rzuca


def test_draft_dry_zawiera_swiezosc(monkeypatch):
    _patch_pipeline(monkeypatch)
    r = cd.generuj_system_draft(dry_run=True)
    assert "stale" in r and "stale_days" in r


def test_draft_live_zawiera_swiezosc(monkeypatch):
    _patch_pipeline(monkeypatch, {"n": 0})
    r = cd.generuj_system_draft(dry_run=False)
    assert "stale" in r and r["stale"] is False


# ── godzina startu w nodze dry-runu ─────────────────────────────────────────
#
# Bez niej podglad draftu nie pozwala zbudowac kuponu recznie: `data` mowi tylko,
# ze mecz jest "dzis", a przy podgladzie po poludniu czesc meczow juz trwa. Pole
# `godzina` jest w wynikach `szybkie_pewniaczki_2dni` od zawsze — gubilo sie
# dopiero przy skladaniu `legs`.

def test_noga_dry_runu_ma_godzine_startu(monkeypatch):
    _patch_pipeline(monkeypatch)
    monkeypatch.setattr("footstats.core.quick_picks.szybkie_pewniaczki_2dni",
                        lambda klient, prog, godziny, cien=True: [
                            {"gospodarz": "A", "goscie": "B", "liga": "ENG",
                             "data": "2099-08-01", "godzina": "20:45",
                             "odds": {"1": 1.8}},
                        ])

    r = cd.generuj_system_draft(dni=1, dry_run=True)

    assert r["legs"][0]["godzina"] == "20:45", r["legs"][0]


def test_brak_godziny_nie_wywala_draftu(monkeypatch):
    """Zrodlo zapasowe (API-Football) nie zawsze poda godzine."""
    _patch_pipeline(monkeypatch)

    r = cd.generuj_system_draft(dni=1, dry_run=True)

    assert r["ok"] and r["legs"][0]["godzina"] == ""
