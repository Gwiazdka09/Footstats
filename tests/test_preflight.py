"""Preflight nie może zgłaszać PASS, gdy aplikacja i tak nie ruszy."""
from scripts import preflight_footstats as pf


def test_placeholder_w_wymaganej_zmiennej_to_blad(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "changeme" * 5)
    assert pf._check_var("JWT_SECRET", True, "JWT", 32) == (pf.RED, "PLACEHOLDER")
    monkeypatch.setenv("JWT_SECRET", "krotki")
    assert pf._check_var("JWT_SECRET", True, "JWT", 32)[0] == pf.RED
    assert pf._check_var("JWT_SECRET", False, "JWT", 32)[0] == pf.YELLOW


def test_brak_database_url_to_blad(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "")
    assert pf._check_db() == (False, "Brak DATABASE_URL")


def test_awaria_bazy_nie_udaje_konta_admina(monkeypatch):
    def padnij():
        raise RuntimeError("baza lezy")

    monkeypatch.setattr("footstats.utils.db.connect", padnij)
    assert pf._check_admin_user() == (False, "baza lezy")
