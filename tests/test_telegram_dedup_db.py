"""Dedup wysyłek Telegrama w Postgresie — fake DB, zero sieci i zero prod."""
import logging

import pytest

from footstats.utils import telegram_notify as tn

DANE = {"kupon_a": {"zdarzenia": [{"mecz": "A - B", "typ": "1", "kurs": 1.5}],
                    "kurs_laczny": 1.5}}


class FakeDB:
    """Minimalna atrapa bazy: trzyma zajęte (hash) i zapamiętuje zapytania."""

    def __init__(self, fail: bool = False) -> None:
        self.zajete: set[str] = set()
        self.sql: list[str] = []
        self.fail = fail
        self._row = None

    def __call__(self):
        if self.fail:
            raise RuntimeError("baza padła")
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=()):
        self.sql.append(sql)
        self._row = None
        if sql.startswith("INSERT"):
            h = params[0]
            if h not in self.zajete:
                self.zajete.add(h)
                self._row = {"hash": h}
        elif sql.startswith("DELETE"):
            self.zajete.discard(params[0])
        return self

    def fetchone(self):
        return self._row


@pytest.fixture
def srodowisko(monkeypatch, tmp_path):
    monkeypatch.setattr(tn, "_DEDUP_FILE", tmp_path / "dedup.json")
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://fake/test")
    db = FakeDB()
    monkeypatch.setattr(tn, "_connect", db)
    wyslane: list[str] = []
    monkeypatch.setattr(tn, "_send", lambda m, *a, **k: wyslane.append(m) or True)
    return db, wyslane


def test_pierwsze_zajecie_wysyla_drugie_pomija(srodowisko):
    db, wyslane = srodowisko
    assert tn.send_kupon(DANE) is True
    assert tn.send_kupon(DANE) is False
    assert len(wyslane) == 1
    assert any("CREATE TABLE IF NOT EXISTS telegram_sent" in q for q in db.sql)


def test_blad_wysylki_zwalnia_zajecie(srodowisko, monkeypatch):
    db, _ = srodowisko
    monkeypatch.setattr(tn, "_send", lambda *a, **k: False)
    assert tn.send_kupon(DANE) is False
    assert db.zajete == set()
    monkeypatch.setattr(tn, "_send", lambda *a, **k: True)
    assert tn.send_kupon(DANE) is True


def test_wyjatek_wysylki_zwalnia_zajecie_i_propaguje(srodowisko, monkeypatch):
    db, _ = srodowisko

    def boom(*a, **k):
        raise ConnectionError("sieć")

    monkeypatch.setattr(tn, "_send", boom)
    with pytest.raises(ConnectionError):
        tn.send_kupon(DANE)
    assert db.zajete == set()


def test_bez_database_url_dedup_plikowy(monkeypatch, tmp_path):
    monkeypatch.setattr(tn, "_DEDUP_FILE", tmp_path / "dedup.json")
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)

    def nie_wolno():
        raise AssertionError("nie wolno łączyć z bazą")

    monkeypatch.setattr(tn, "_connect", nie_wolno)
    wyslane: list[str] = []
    monkeypatch.setattr(tn, "_send", lambda m, *a, **k: wyslane.append(m) or True)
    assert tn.send_kupon(DANE) is True
    assert tn.send_kupon(DANE) is False
    assert len(wyslane) == 1


def test_oserror_na_pliku_to_warning_nie_wyjatek(monkeypatch, tmp_path, caplog):
    monkeypatch.setenv("DATABASE_URL", "")
    plik = tmp_path / "jest_plikiem"
    plik.write_text("x")
    monkeypatch.setattr(tn, "_DEDUP_FILE", plik / "dedup.json")  # mkdir → OSError
    with caplog.at_level(logging.WARNING):
        tn._mark_sent("abc")
    assert "nie można zapisać pliku dedup" in caplog.text


def test_blad_db_fallback_plikowy(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(tn, "_DEDUP_FILE", tmp_path / "dedup.json")
    monkeypatch.setenv("DATABASE_URL", "postgresql://fake/test")
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(tn, "_connect", FakeDB(fail=True))
    wyslane: list[str] = []
    monkeypatch.setattr(tn, "_send", lambda m, *a, **k: wyslane.append(m) or True)
    with caplog.at_level(logging.WARNING):
        assert tn.send_kupon(DANE) is True
        assert tn.send_kupon(DANE) is False
    assert len(wyslane) == 1
    assert "fallback plikowy" in caplog.text
