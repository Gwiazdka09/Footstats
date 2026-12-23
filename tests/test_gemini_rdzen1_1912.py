"""Regresje z przeglądu Gemini modułu rdzen-1 (19.12)."""
import json
from datetime import datetime, timezone

import footstats.daily_agent_output as dao


def test_zapis_kuponu_z_kursem_none_nie_rzuca(tmp_path, monkeypatch):
    monkeypatch.setattr(dao, "LOGS_DIR", tmp_path / "nowy" / "logs")
    dane = {
        "kupon_a": {"zdarzenia": [{"nr": 1, "mecz": "A – B", "typ": "1", "kurs": None}],
                    "kurs_laczny": 2.0},
        "top3": [{"mecz": "A – B", "typ": "1", "kurs": None, "ev_netto": 1.0}],
    }
    sciezka = dao._zapisz_txt(dane, 10.0, 5.0)
    assert "@0.00" in sciezka.read_text(encoding="utf-8")


def test_ev_bb_liczone_jako_p_razy_kurs():
    from footstats.betbuilder import fmt_bb_sugestie
    # p=50%, kurs rynkowy 2.4 → EV = 0.5*2.4 − 1 = +20%
    wynik = fmt_bb_sugestie(["1 & Over 1.5 (Szansa: 50%)"], kurs_rynkowy=2.4)
    assert "EV=+20%" in wynik[0]


def test_get_updates_allowed_updates_jako_json(monkeypatch):
    import footstats.telegram_bot as tb
    zlapane = {}

    class _R:
        def json(self):
            return {"ok": True, "result": []}

    def _get(url, params=None, timeout=None):
        zlapane.update(params)
        return _R()

    monkeypatch.setattr(tb.requests, "get", _get)
    monkeypatch.setattr(tb, "_token", lambda: "x")
    tb._get_updates()
    assert json.loads(zlapane["allowed_updates"]) == ["message"]


def test_start_porownuje_waznosc_noncu_w_utc(monkeypatch):
    import footstats.telegram_bot as tb
    zlapane = {}

    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql, params=()):
            zlapane.setdefault("params", params)

            class _C:
                def fetchone(self):
                    return None
            return _C()

    import footstats.utils.db as db
    monkeypatch.setattr(db, "connect", lambda: _Conn())
    tb._cmd_start("123", "abc")
    teraz_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H")
    assert zlapane["params"][1].startswith(teraz_utc)


def test_flashscore_mobi_dekoduje_encje_html():
    from footstats.scrapers.sources.flashscore_source import FlashScoreSource
    src = FlashScoreSource.__new__(FlashScoreSource)
    linia = ('<span>19:00</span>Brighton &amp; Hove Albion - Nott&#039;m Forest '
             '<a href="/match/abc/" class="fin">2:1</a>')
    wyniki = src._parsuj_mobi_html(linia + "<br />", "2026-12-19")
    assert len(wyniki) == 1
    assert wyniki[0].home == "Brighton & Hove Albion"
    assert wyniki[0].away == "Nott'm Forest"


def test_powiadomienie_windows_nie_wkleja_tekstu_do_skryptu(monkeypatch):
    zlapane = {}

    def _popen(args, **kw):
        zlapane["skrypt"] = args[-1]
        zlapane["env"] = kw.get("env") or {}

    monkeypatch.setattr(dao, "_jest_windows", lambda: True)
    monkeypatch.setattr(dao.subprocess, "Popen", _popen)
    zly = "Nott’m Forest’; Remove-Item C:\\x; ’"
    dao._powiadomienie_windows("Tytuł", zly)
    assert "Remove-Item" not in zlapane["skrypt"]
    assert zlapane["env"]["FOOTSTATS_TOAST_TEKST"] == zly
