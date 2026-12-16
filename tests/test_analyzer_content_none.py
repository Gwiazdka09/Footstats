"""Model rozumujacy ucieta na max_tokens zwraca content=None — nie moze to wywalic TypeError."""
from __future__ import annotations

import sys

import pytest

import footstats.ai.analyzer as an
from footstats.ai.analyzer_helpers import _wyciagnij_json
from tests.test_analyzer_zapytanie import _Klient, _Odpowiedz


@pytest.fixture
def groq(monkeypatch):
    stan: dict = {"klient": None}

    class _FakeGroqLib:
        @staticmethod
        def Groq(api_key: str):
            return stan["klient"]

    monkeypatch.setitem(sys.modules, "groq", _FakeGroqLib)
    monkeypatch.setenv("GROQ_API_KEY", "gsk_testowy")
    monkeypatch.setattr(an, "_get_kalibracja_blok", lambda: "")
    monkeypatch.setattr(an, "_get_liga_statystyki_blok", lambda: "")
    return stan


def test_content_none_przy_length_zwraca_str(groq):
    groq["klient"] = _Klient(_Odpowiedz(None, "length"), _Odpowiedz(None, "length"))
    wynik = an._zapytaj_typera("prompt")
    assert isinstance(wynik, str)
    assert isinstance(_wyciagnij_json(wynik), dict)


def test_content_none_bez_length_zwraca_str(groq):
    groq["klient"] = _Klient(_Odpowiedz(None, "stop"))
    assert isinstance(an._zapytaj_typera("prompt"), str)


def test_wyciagnij_json_toleruje_none():
    assert isinstance(_wyciagnij_json(None), dict)  # type: ignore[arg-type]
