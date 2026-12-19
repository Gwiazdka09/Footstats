"""Regresje z przeglądu Gemini modułu scrapers-5 (19.12)."""
from footstats.scrapers import sts_inspiracje as si


def test_dopasuj_czyta_lambdy_z_pred_ml_bzzoiro_v2(monkeypatch):
    ticket = {"gosp": "Legia", "gosc": "Lech", "typy": ["1"], "total_odds": 2.0}
    monkeypatch.setattr(si, "znajdz_kurs", lambda g, a, t: ticket)
    zlapane = {}

    def _ocen(t, lh, la):
        zlapane["l"] = (lh, la)
        return {"signal": "X"}

    monkeypatch.setattr(si, "ocen_sygnal", _ocen)
    pred = {"gosp": "Legia", "gosc": "Lech",
            "pred_ml": {"expected_home_goals": 1.6, "expected_away_goals": 0.9}}
    si.dopasuj_do_predykcji([ticket], [pred])
    assert zlapane["l"] == (1.6, 0.9)
