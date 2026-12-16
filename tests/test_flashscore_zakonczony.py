"""FlashScore mobi: zakonczony mecz to dokladnie klasa `fin`, nie podciag."""
from __future__ import annotations

import pytest

from footstats.scrapers.flashscore_results import _parse_mobi_html
from footstats.scrapers.sources.flashscore_source import FlashScoreSource


def _html(klasa: str, wynik: str = "2:1") -> str:
    return (
        '<span>19:00</span>Legia Warszawa - Lech Poznan '
        f'<a href="/match/abc/" class="{klasa}">{wynik}</a><br />'
    )


@pytest.mark.parametrize("klasa", ["fin", "fin extra", "x fin"])
def test_klasa_fin_to_zakonczony(klasa):
    assert _parse_mobi_html(_html(klasa), "Legia Warszawa", "Lech Poznan") == "2-1"
    assert len(FlashScoreSource()._parsuj_mobi_html(_html(klasa), "2026-06-24")) == 1


@pytest.mark.parametrize("klasa", ["finland", "infinite", "final", "live"])
def test_podciag_fin_to_nie_zakonczony(klasa):
    assert _parse_mobi_html(_html(klasa), "Legia Warszawa", "Lech Poznan") is None
    assert FlashScoreSource()._parsuj_mobi_html(_html(klasa), "2026-06-24") == []


def test_href_z_fin_nie_oznacza_zakonczonego():
    html = ('<span>19:00</span>Legia Warszawa - Lech Poznan '
            '<a href="/match/fin/" class="live">2:1</a><br />')
    assert _parse_mobi_html(html, "Legia Warszawa", "Lech Poznan") is None
    assert FlashScoreSource()._parsuj_mobi_html(html, "2026-06-24") == []


def test_wynik_ze_smieciami_po_liczbach_odrzucony():
    assert _parse_mobi_html(_html("fin", "2:1 pen"), "Legia Warszawa", "Lech Poznan") is None
