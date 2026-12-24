"""Znaleziska Gemini z przeglądu modułów export i operator (docs/gemini_review.md, 2026-12-18)."""
import os
import subprocess
import sys
from datetime import date

import pytest


# G-operator-1: `--help` wychodzi PRZED rozliczeniem kuponów.
def test_settlement_help_nie_rozlicza(monkeypatch):
    from footstats.core import coupon_settlement as cs
    wolane = []
    monkeypatch.setattr(cs, "settle_active_coupons", lambda **kw: wolane.append(kw))
    with pytest.raises(SystemExit) as e:
        cs._main(["--help"])
    assert e.value.code == 0
    assert wolane == []


def test_settlement_cli_przekazuje_dry_run(monkeypatch):
    from footstats.core import coupon_settlement as cs
    wolane = []
    monkeypatch.setattr(cs, "settle_active_coupons", lambda **kw: wolane.append(kw))
    cs._main(["--dry-run"])
    assert wolane == [{"dry_run": True, "verbose": True}]
    with pytest.raises(SystemExit):
        cs._main(["--days-back", "5"])  # opcja bez efektu usunieta (Sourcery #150)


def test_bankroll_help_bez_ddl():
    env = {**os.environ, "DATABASE_URL": "", "PYTHONPATH": "src"}
    r = subprocess.run([sys.executable, "-m", "footstats.core.bankroll", "--help"],
                       capture_output=True, text=True, env=env, timeout=60,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert r.returncode == 0
    assert "usage" in r.stdout.lower()
    assert "Aktualny bankroll" not in r.stdout


# G-operator-2/3: health bez loginu, jeden login na sesję, data meczu w oknie 14 dni.
class _Odp:
    def __init__(self, status=200, dane=None):
        self.status_code = status
        self._dane = dane if dane is not None else {}
        self.text = ""

    def json(self):
        return self._dane


class _Klient:
    def __init__(self):
        self.posty = []

    def get(self, url, headers=None):
        return _Odp(200, {"status": "ok"})

    def post(self, url, headers=None, json=None):
        self.posty.append((url, json))
        if url == "/api/auth/login":
            return _Odp(200, {"access_token": "tok"})
        return _Odp(200, {"validated": True})


def test_smoke_health_bez_logowania(monkeypatch):
    from footstats.operator import smoke_api as s
    klient = _Klient()
    monkeypatch.setattr(s, "_client", lambda: klient)
    monkeypatch.setattr(s, "_token_cache", None)
    assert s.run_api_check("health", "api.health").ok
    assert klient.posty == []


def test_smoke_jeden_login_na_sesje(monkeypatch):
    from footstats.operator import smoke_api as s
    klient = _Klient()
    monkeypatch.setattr(s, "_client", lambda: klient)
    monkeypatch.setattr(s, "_token_cache", None)
    monkeypatch.setenv("FOOTSTATS_PASSWORD", "x")
    s.run_api_check("coupon_place_validate", "a")
    s.run_api_check("coupon_place_validate", "b")
    loginy = [u for u, _ in klient.posty if u == "/api/auth/login"]
    assert len(loginy) == 1


def test_smoke_data_meczu_w_oknie(monkeypatch):
    from footstats.operator import smoke_api as s
    klient = _Klient()
    monkeypatch.setattr(s, "_client", lambda: klient)
    monkeypatch.setattr(s, "_token_cache", "tok")
    assert s.run_api_check("coupon_place_validate", "a").ok
    dane = [j for u, j in klient.posty if u == "/api/coupon/place"][0]
    dni = (date.fromisoformat(dane["match_date"]) - date.today()).days
    assert 0 <= dni <= 14


# G-operator-5: błąd Groqa nie trafia do bazy; polskie klucze nóg.
def test_review_blad_groqa_oznaczony(monkeypatch):
    import footstats.ai.analyzer as an
    import footstats.data.context_scraper as ctx
    from footstats.operator.review import review_coupons
    konteksty = []
    monkeypatch.setattr(ctx, "get_match_context", lambda h, a, l: konteksty.append((h, a)) or {})

    def _boom(*a, **k):
        raise RuntimeError("429")
    monkeypatch.setattr(an, "ai_sprawdz_kupon", _boom)
    kupon = {"id": 7, "legs": [{"gospodarz": "Lech", "goscie": "Legia", "typ": "1", "kurs": 2.0}]}
    monkeypatch.setattr("footstats.operator.review._legs_from_coupon", lambda c: c["legs"])
    wynik = review_coupons([kupon])
    assert wynik[0]["ai_ok"] is False
    assert konteksty == [("Lech", "Legia")]


def test_run_review_nie_zapisuje_bledu(monkeypatch):
    from footstats.operator import workflow as wf
    zapisane = []
    monkeypatch.setattr(wf, "review_coupons", lambda rows, max_legs: [
        {"coupon_id": 1, "legs_count": 1, "ai_review": "Groq error: x", "ai_ok": False},
        {"coupon_id": 2, "legs_count": 1, "ai_review": "ok", "ai_ok": True},
    ])
    monkeypatch.setattr(wf, "append_review_to_coupon", lambda cid, txt, uid: zapisane.append(cid))
    monkeypatch.setattr("footstats.core.coupon_tracker.get_active_coupons", lambda user_id: [{"id": 1}])
    o = wf.OperatorWorkflow.__new__(wf.OperatorWorkflow)
    o._user_id = 1
    monkeypatch.setattr(o, "_notify", lambda t: None)
    monkeypatch.setattr(o, "_save_state", lambda p, d: None)
    o.run_review()
    assert zapisane == [2]


# G-operator-6: run_smoke pomija wskazane zdolności (preflight nie dwa razy).
def test_run_smoke_pomija(monkeypatch):
    from footstats.operator import workflow as wf
    from footstats.operator.manifest import Capability
    from footstats.operator.runner import RunResult
    caps = [Capability(id="scripts.preflight", label="p", category="s", cmd=["x"]),
            Capability(id="inne", label="i", category="s", cmd=["y"])]
    monkeypatch.setattr(wf, "iter_runnable", lambda: caps)
    monkeypatch.setattr(wf, "run_capability", lambda c: RunResult(c.id, True, 0, 0.0, "", ""))
    o = wf.OperatorWorkflow.__new__(wf.OperatorWorkflow)
    o._user_id = 1
    monkeypatch.setattr(o, "_save_state", lambda p, d: None)
    wyn = o.run_smoke(pomin=frozenset({"scripts.preflight"}))
    assert [r.capability_id for r in wyn] == ["inne"]


# G-export-2: tekst do Paragraph escapowany, komórki tabel nie.
def test_pdf_xml_escapuje():
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph
    from footstats.export.pdf_font import _pdf, _pdf_xml
    assert "&amp;" in _pdf_xml("Brighton & Hove Albion")
    assert _pdf("Brighton & Hove Albion").count("&amp;") == 0
    Paragraph(_pdf_xml("Brighton & Hove <Albion>"), getSampleStyleSheet()["Normal"])
