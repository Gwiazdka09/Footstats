"""Pisownia klubów: Bzzoiro i FlashScore kontra historia football-data."""
import pandas as pd
import pytest

from footstats.utils.normalize import PROG_DOPASOWANIA_MECZU
from footstats.core.poisson import _kanoniczne_nazwy
from footstats.data.historical_loader import load_cached
from footstats.utils.normalize import team_similarity

HISTORIA = [
    ("Brighton & Hove Albion", "Brighton"),
    ("Peterborough United", "Peterboro"),
    ("Oxford United", "Oxford"),
    ("Queens Park Rangers", "QPR"),
    ("Plymouth Argyle", "Plymouth"),
    ("Wycombe Wanderers", "Wycombe"),
    ("CE Sabadell", "Sabadell"),
    ("SSC Napoli", "Napoli"),
    ("Universitatea Craiova", "Univ. Craiova"),
    ("FCV Farul Constanța", "Farul Constanta"),
    ("ACS Sepsi OSK Sfântu Gheorghe", "Sepsi Sf. Gheorghe"),
    ("CS Marítimo", "Maritimo"),
    ("CF Estrela Amadora", "Estrela"),
    ("Fortuna Sittard", "For Sittard"),
    ("NEC Nijmegen", "Nijmegen"),
    ("Olympiacos FC", "Olympiakos"),
    ("AEK Athens", "AEK"),
    ("APS Atromitos Athinon", "Atromitos"),
    ("NPS Volos", "Volos NFC"),
    ("AE Kifisia", "Kifisia"),
    ("GFS Panetolikos", "Panetolikos"),
    ("APO Levadiakos", "Levadeiakos"),
    ("Aris Thessaloniki", "Aris"),
    ("KVC Westerlo", "Westerlo"),
    ("Royale Union Saint-Gilloise", "St. Gilloise"),
    ("SV Zulte Waregem", "Waregem"),
    ("RSC Anderlecht", "Anderlecht"),
    ("Royal Antwerp FC", "Antwerp"),
    ("Sint-Truidense VV", "St Truiden"),
    ("BK Häcken", "Hacken"),
    ("Jagiellonia Białystok", "Jagiellonia"),
    ("Legia Warszawa", "Legia"),
    ("Wisła Kraków", "Wisla"),
    ("Aalesunds FK", "Aalesund"),
    ("IK Start", "Start"),
    ("Red Bull Salzburg", "Salzburg"),
    ("WSG Tirol", "Tirol"),
    ("FC Lausanne-Sport", "Lausanne"),
    ("Argentinos Juniors", "Argentinos Jrs"),
    ("Club Atlético Belgrano", "Belgrano"),
    ("Estudiantes de Río Cuarto", "Estudiantes Rio Cuarto"),
    ("Atlético San Luis", "Atl. San Luis"),
    ("Saint-Étienne", "St Etienne"),
    ("Olympique de Marseille", "Marseille"),
    ("AJ Auxerre", "Auxerre"),
    ("LOSC Lille", "Lille"),
    ("OGC Nice", "Nice"),
    ("Real Racing Club", "Santander"),
    ("Standard Liège", "Standard"),
    ("Stade Rennais", "Rennes"),
    ("POT Iraklis", "Iraklis"),
    ("Asteras Aktor", "Asteras Tripolis"),
    ("Nottingham Forest", "Nott'm Forest"),
    ("Borussia M'gladbach", "M'gladbach"),
]

WYNIKI = [  # (nazwa z Bzzoiro, nazwa z FlashScore) — odczytane ze strony 24.12
    ("Nottingham Forest", "Nottingham"),
    ("Borussia M'gladbach", "B. Monchengladbach"),
    ("Real Racing Club", "Racing Santander"),
    ("Standard Liège", "St. Liege"),
    ("Stade Rennais", "Rennes"),
    ("POT Iraklis", "Iraklis 1908"),
    ("Asteras Aktor", "Asteras Tripolis"),
    ("Celta Fortuna", "Celta Vigo B"),
    ("Fath Union Sport", "FUS Rabat"),
    ("Raja Club Athletic", "Raja Casablanca"),
    ("Difaâ Hassani El-Jadidi", "Difaa El Jadidi"),
    ("Wydad Sportive Témara", "Widad Temara"),
    ("Maghreb Fes", "Maghreb Fez"),
    ("Moghreb Atlético Tetuán", "Moghreb Tetouan"),
]

ROZNE_KLUBY = [
    ("Nottingham Forest", "Notts County"),
    ("Real Racing Club", "Racing Club"),
    ("Standard Liège", "RFC Liege"),
    ("Standard Liège", "Standard Femina"),
    ("Standard Liège", "Standard Sumgayit"),
    ("Real Racing Club", "Real Santander"),
    ("POT Iraklis", "Iraklis Thermaikou"),
    ("POT Iraklis", "Iraklis Yerolakkou"),
    ("Stade Rennais", "TA Rennes"),
    ("Celta Fortuna", "Celta Vigo"),
    ("Wydad Sportive Témara", "Wydad Casablanca"),
    ("Raja Club Athletic", "Wydad AC"),
    ("Raja Club Athletic", "Raja Beni Mellal"),
    ("Nottingham Forest", "Nottingham U21"),
    ("Asteras Aktor", "Asteras Tripolis B"),
]


@pytest.fixture(scope="module")
def ramka() -> pd.DataFrame:
    df = load_cached(z_af=False)
    return df.rename(columns={"home": "gospodarz", "away": "goscie", "date": "data"})


@pytest.mark.parametrize("zrodlo, historia", HISTORIA)
def test_nazwa_trafia_w_historie(ramka, zrodlo, historia):
    assert _kanoniczne_nazwy(ramka, zrodlo, zrodlo)[0] == historia


def test_san_luis_spoza_meksyku_nie_dostaje_cudzej_historii(ramka):
    assert _kanoniczne_nazwy(ramka, "San Luis", "San Luis")[0] == "San Luis"


def test_wisla_plock_zostaje_osobnym_klubem(ramka):
    assert _kanoniczne_nazwy(ramka, "Wisła Płock", "Wisła Kraków") == ("Wisla Plock", "Wisla")


@pytest.mark.parametrize("bzzoiro, flashscore", WYNIKI)
def test_wynik_flashscore_rozlicza_mecz(bzzoiro, flashscore):
    assert team_similarity(bzzoiro, flashscore) >= PROG_DOPASOWANIA_MECZU


@pytest.mark.parametrize("a, b", ROZNE_KLUBY)
def test_podobne_nazwy_innych_klubow_nie_lacza_sie(a, b):
    assert team_similarity(a, b) < PROG_DOPASOWANIA_MECZU
