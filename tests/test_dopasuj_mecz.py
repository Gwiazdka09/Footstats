"""`_dopasuj_mecz` — dopasowanie nogi kuponu do meczu wymaga OBU druzyn (nie OR)."""
from footstats.ai.analyzer_helpers import _dopasuj_mecz

WYNIKI = [
    {"gospodarz": "Inter", "goscie": "Milan", "id": 1},
    {"gospodarz": "Internacional", "goscie": "Gremio", "id": 2},
    {"gospodarz": "Union Berlin", "goscie": "Mainz", "id": 3},
    {"gospodarz": "Union SG", "goscie": "Genk", "id": 4},
]


def test_kolizja_nazw_zwraca_wlasciwy_mecz():
    assert _dopasuj_mecz("Internacional vs Gremio", WYNIKI)["id"] == 2


def test_kolizja_union():
    assert _dopasuj_mecz("Union SG vs Genk", WYNIKI)["id"] == 4


def test_zwykle_dopasowanie():
    assert _dopasuj_mecz("Inter vs Milan", WYNIKI)["id"] == 1


def test_dopasowanie_bez_wielkosci_liter_i_z_myslnikiem():
    assert _dopasuj_mecz("union berlin - mainz", WYNIKI)["id"] == 3


def test_fallback_podciag_oboch_druzyn():
    assert _dopasuj_mecz("Inter Mediolan: Inter vs Milan (Serie A)", WYNIKI)["id"] == 1


def test_brak_dopasowania_zwraca_pusty_dict():
    assert _dopasuj_mecz("Real vs Barca", WYNIKI) == {}


def test_jedna_druzyna_niejednoznaczna_nie_wystarcza():
    # "union" pasuje do dwoch meczow tego dnia → brak dopasowania zamiast zgadywania
    assert _dopasuj_mecz("Union vs Roma", WYNIKI) == {}


def test_jedna_druzyna_jednoznaczna_wystarcza_przy_skrocie_llm():
    # LLM skrocil nazwe gosci ("Man Utd"), gospodarz pasuje tylko do jednego meczu
    wyniki = [
        {"gospodarz": "Liverpool", "goscie": "Manchester United", "id": 7},
        {"gospodarz": "Arsenal", "goscie": "Chelsea", "id": 8},
    ]
    assert _dopasuj_mecz("Liverpool vs Man Utd", wyniki)["id"] == 7


def test_pusty_napis():
    assert _dopasuj_mecz("", WYNIKI) == {}
    assert _dopasuj_mecz(None, WYNIKI) == {}  # type: ignore[arg-type]
