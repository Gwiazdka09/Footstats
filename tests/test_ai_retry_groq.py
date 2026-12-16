"""Retry dziala na realnym wywolaniu Groqa (_groq_call_impl), nie na funkcji bez I/O."""
import sys
import types

import pytest
from tenacity import wait_none

from footstats.ai import client as ac


def _fake_groq(monkeypatch, create):
    """Podstawia moduł `groq` z klientem, którego `create` robi test."""
    class _Completions:
        pass

    _Completions.create = staticmethod(create)

    class _Groq:
        def __init__(self, api_key: str) -> None:
            self.chat = types.SimpleNamespace(completions=_Completions())

    monkeypatch.setitem(sys.modules, "groq", types.SimpleNamespace(Groq=_Groq))
    monkeypatch.setattr(ac._groq_call_impl.retry, "wait", wait_none())


def _resp(tekst: str):
    msg = types.SimpleNamespace(content=tekst)
    return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])


def test_retry_przy_bledzie_przejsciowym(monkeypatch):
    wywolania = []

    def create(**kw):
        wywolania.append(1)
        if len(wywolania) < 3:
            raise ConnectionError("timeout")
        return _resp("ok")

    _fake_groq(monkeypatch, create)
    assert ac._groq_call_impl("k", "p", 10) == "ok"
    assert len(wywolania) == 3


def test_brak_retry_przy_413(monkeypatch):
    wywolania = []

    def create(**kw):
        wywolania.append(1)
        raise RuntimeError("Error code: 413 - Request too large")

    _fake_groq(monkeypatch, create)
    with pytest.raises(RuntimeError, match="413"):
        ac._groq_call_impl("k", "p", 10)
    assert len(wywolania) == 1


def test_po_wyczerpaniu_prob_rzuca_oryginalny_wyjatek(monkeypatch):
    def create(**kw):
        raise ConnectionError("padl")

    _fake_groq(monkeypatch, create)
    with pytest.raises(ConnectionError):
        ac._groq_call_impl("k", "p", 10)
