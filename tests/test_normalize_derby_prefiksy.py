"""Kolizje przez zdejmowanie prefiksow tozsamosci (Atletico/Sporting/TPS...).

Atletico Madrid -> "ath madrid" wobec Real Madrid dawalo 0.76, a TPS Turku
wobec Inter Turku 0.80 — oba powyzej progow rozliczen (0.60/0.70).
Jednowyrazowe "Sporting"/"TPS" normalizowaly sie do "" i dwie takie nazwy
byly rowne (1.0).
"""
import pytest

from footstats.utils.normalize import normalize_team_name, team_similarity


@pytest.mark.parametrize("a,b", [
    ("Atletico Madrid", "Real Madrid"),
    ("Real Madrid", "Atletico Madrid"),
    ("Atl. Madrid", "Real Madrid"),
    ("Ath Madrid", "Real Madrid"),
    ("TPS Turku", "Inter Turku"),
    ("Turku PS", "Inter Turku"),
])
def test_derby_tego_samego_miasta_ponizej_progow_rozliczen(a: str, b: str) -> None:
    assert team_similarity(a, b) < 0.5


@pytest.mark.parametrize("nazwa", ["Sporting", "TPS", "Atletico", "Deportivo"])
def test_jednowyrazowy_prefiks_tozsamosci_zostaje_soba(nazwa: str) -> None:
    assert normalize_team_name(nazwa) == nazwa.lower()


def test_dwie_rozne_jednowyrazowe_nazwy_nie_sa_rowne() -> None:
    assert team_similarity("Sporting", "TPS") < 0.5


def test_pozytywne_dopasowania_nie_psuja_sie() -> None:
    assert team_similarity("Atletico Madrid", "Atletico Madrid") == 1.0
    assert team_similarity("Atletico Madrid", "Ath Madrid") >= 0.7


def test_klucze_wielotokenowe_bez_zmian() -> None:
    assert normalize_team_name("Atletico Madrid") == "ath madrid"
    assert normalize_team_name("Sporting CP") == "sp lisbon"
    assert normalize_team_name("FC") == ""
