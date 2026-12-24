"""Alarm wieku datasetu: 24.12.2026 historia konczyla sie 46 dni wczesniej, w ciszy."""
from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from footstats.core import alarmy_jakosci as aj

_PRAWDZIWY_WIEK = aj.wiek_datasetu_dni  # przed podmiana z conftest


def _zapisz(monkeypatch, tmp_path: Path, daty: list[str]) -> None:
    plik = tmp_path / "d.parquet"
    pd.DataFrame({"date": pd.to_datetime(daty)}).to_parquet(plik)
    monkeypatch.setattr("footstats.data.historical_loader.sciezka_pelnego", lambda: plik)


def test_wiek_liczony_od_najnowszego_meczu(monkeypatch, tmp_path):
    _zapisz(monkeypatch, tmp_path, ["2026-11-08", "2026-10-01"])
    assert _PRAWDZIWY_WIEK(date(2026, 12, 24)) == 46


def test_brak_pliku_i_pusty_plik_daja_none(monkeypatch, tmp_path):
    _zapisz(monkeypatch, tmp_path, [])
    assert _PRAWDZIWY_WIEK() is None
    monkeypatch.setattr("footstats.data.historical_loader.sciezka_pelnego",
                        lambda: tmp_path / "nie_ma.parquet")
    assert _PRAWDZIWY_WIEK() is None


@pytest.mark.parametrize("wiek,alarm", [(0, False), (21, False), (22, True), (None, True)])
def test_prog(monkeypatch, wiek, alarm):
    monkeypatch.setattr(aj, "wiek_datasetu_dni", lambda: wiek)
    powody, zwrocony = aj.sprawdz_wiek_datasetu()
    assert bool(powody) is alarm
    assert zwrocony == wiek


def test_monitor_wola_kontrole_wieku():
    zrodlo = Path("src/footstats/api/routes/status.py").read_text(encoding="utf-8")
    assert "= sprawdz_wiek_datasetu()" in zrodlo
