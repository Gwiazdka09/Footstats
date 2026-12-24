import logging
import re
import unicodedata

log = logging.getLogger(__name__)

# Znaczniki dogrywki i karnych. Dopasowanie po CALYCH slowach — inaczej nazwa
# zawierajaca "pen" (np. "Openda") falszywie unieważnialaby wynik.
_DOGRYWKA = re.compile(r"(?<![a-z])(aet|a\.e\.t\.?|et|dogrywk\w*)(?![a-z])", re.IGNORECASE)
_KARNE = re.compile(r"(?<![a-z])(pens?|ap|karn\w*|k\.k\.)(?![a-z])", re.IGNORECASE)

# Prog linii: kropka ALBO przecinek dziesietny ("2.5" == "2,5"). Wczesniej "2,5" dawalo
# prog "2" (wiec "Under 2,5" przy 1-1 = 2<2 = PRZEGRANA, a powinno byc WYGRANA).
_LICZBA = r"\d+(?:[.,]\d+)?"


def gole_90min_z_fixture(fixture: dict) -> tuple[int, int] | None:
    """Gole z fixture API-Football liczone po 90 minutach (zasada: rozliczamy 90 min).

    FT: `goals`. AET/PEN: `goals` zawiera dogrywke (i karne), wiec bierzemy
    `score.fulltime`; gdy go brak -> None (nie da sie uczciwie rozliczyc).
    """
    status = fixture.get("fixture", {}).get("status", {}).get("short", "")
    if status in ("AET", "PEN"):
        zrodlo = (fixture.get("score") or {}).get("fulltime") or {}
    else:
        zrodlo = fixture.get("goals") or {}
    home, away = zrodlo.get("home"), zrodlo.get("away")
    if home is None or away is None:
        return None
    return home, away


def gole_90min_z_fdb(mecz: dict) -> tuple[int, int] | None:
    """Gole z meczu football-data.org (API v4) po 90 minutach.

    `fullTime` zawiera tam dogrywke ORAZ rzuty karne: przyklad z dokumentacji
    (general/v4/overtime) ma `fullTime` 7-6 przy `regularTime` 1-1. Dlatego po
    dogrywce i karnych bierzemy `regularTime`, a gdy go brak -> None.
    """
    score = mecz.get("score") or {}
    po_90 = score.get("duration") in ("EXTRA_TIME", "PENALTY_SHOOTOUT")
    zrodlo = score.get("regularTime" if po_90 else "fullTime") or {}
    home, away = zrodlo.get("home"), zrodlo.get("away")
    if home is None or away is None:
        return None
    return home, away


def _na_liczbe(tekst: str) -> float:
    return float(tekst.replace(",", "."))


# Separator czlonow typu zlozonego: "&", "+", " i ", " and ", " oraz " albo przecinek
# MIEDZY rynkami. Przecinek wewnatrz liczby ("2,5") nie jest separatorem.
_SEPARATOR = re.compile(r"\s*&\s*|\s*\+\s*|\s+(?:I|AND|ORAZ)\s+|\s*(?:(?<!\d),|,(?!\d))\s*")

# Rynki polowy ("1H", "2H", "1. polowa", "HT", "1st half"). Oceny polowy nie ma —
# jedyny rynek z HT (GG2H) obsluzony jest osobno — wiec nie zgadujemy: None. Bez tego
# "1H OVER 0.5" brany byl za prog "1".
_POLOWA = re.compile(
    r"(?<!\w)(?:[12]H|HT|FH|SH|[12]ST|[12]ND|HALF\w*|PO[ŁL](?:OW\w*)?)(?!\w)")


def _rozbij_typ(tip: str) -> list[str]:
    """Rozbija typ zlozony na czlony; typ prosty zwraca jako jednoelementowa liste.

    Nie rozbijamy: tresci w nawiasach (opis/szansa), sufiksu "+" progu ("STRZELI 0.5+")
    znaku "+1" po spacji ("HANDICAP +1 GOŚĆ") oraz zapisu "[1X2] & GG2H" (jeden rynek).
    """
    def maska(m: re.Match) -> str:
        return "\0" * len(m.group(0))

    z_maska = re.sub(r"\([^)]*\)", maska, tip)
    z_maska = re.sub(r"(?<=\d)\+(?=\s*(?:$|[&+,\x00]|(?:I|AND|ORAZ)\s))", maska, z_maska)
    z_maska = re.sub(r"(?<=\s)\+(?=\d)", maska, z_maska)   # znak: "HANDICAP +1 GOŚĆ"
    z_maska = re.sub(r"(?<!\w)[1X2]\s*&\s*GG2H(?!\w)", maska, z_maska)
    czlony, start = [], 0
    for sep in _SEPARATOR.finditer(z_maska):
        czlony.append(tip[start:sep.start()])
        start = sep.end()
    czlony.append(tip[start:])
    return [c.strip() for c in czlony if c.strip()]


# ── Rynki statystyczne dziennika (rożne, gol/celne strzały zawodnika) ──────────
# Człony po upper(). Rozliczane tylko gdy podano `statystyki` (patrz espn_stats).
_RE_ROGI = re.compile(rf"^(?:(1|2)\s+)?CORNERS\s+(OVER|UNDER)\s+({_LICZBA})$")
_RE_GOL = re.compile(r"^GOL:\s*(.+)$")
_RE_SOT = re.compile(rf"^SOT:\s*(.+?)\s+(OVER|UNDER)\s+({_LICZBA})$")
_ZNAKI_BEZ_ROZKLADU = str.maketrans({"ł": "l", "ø": "o", "đ": "d", "ß": "ss"})


def normalizuj_nazwisko(nazwa: str) -> str:
    """Nazwa zawodnika: bez akcentów, lower, bez kropek, pojedyncze spacje."""
    tekst = str(nazwa).lower().translate(_ZNAKI_BEZ_ROZKLADU)
    tekst = unicodedata.normalize("NFKD", tekst)
    tekst = "".join(c for c in tekst if not unicodedata.combining(c))
    tekst = tekst.replace(".", "").replace("-", " ")
    return " ".join(tekst.split())


def wymaga_statystyk(tip: str | None) -> bool:
    """Czy którykolwiek człon typu to rynek statystyczny (rożne / GOL / SOT)."""
    tekst = (tip or "").strip().upper()
    if tekst.startswith("BB:") or tekst.startswith("BB "):
        tekst = tekst[3:]
    return any(_RE_ROGI.match(c) or _RE_GOL.match(c) or _RE_SOT.match(c)
               for c in _rozbij_typ(tekst))


def _znajdz_zawodnika(nazwa: str, zawodnicy: dict) -> dict | None:
    """Pełna nazwa równa; w drugiej kolejności samo nazwisko, gdy jednoznaczne."""
    klucz = normalizuj_nazwisko(nazwa)
    if klucz in zawodnicy:
        return zawodnicy[klucz]
    nazwisko = klucz.split()[-1] if klucz else ""
    pasujace = [z for k, z in zawodnicy.items() if k.split() and k.split()[-1] == nazwisko]
    return pasujace[0] if nazwisko and len(pasujace) == 1 else None


def _porownaj(wartosc: int | float, kierunek: str, linia: float) -> int:
    return int(wartosc > linia) if kierunek == "OVER" else int(wartosc < linia)


def _rozlicz_statystyczny(czlon: str, statystyki: dict | None) -> int | None:
    """Człon statystyczny -> 1/0, albo None (brak danych, nie zagrał, dwuznaczność)."""
    if not statystyki:
        return None
    m = _RE_ROGI.match(czlon)
    if m:
        rogi = statystyki.get("corners")
        if not rogi:
            return None
        strona, kierunek, linia = m.groups()
        suma = {"1": rogi[0], "2": rogi[1], None: rogi[0] + rogi[1]}[strona]
        return _porownaj(suma, kierunek, _na_liczbe(linia))
    m = _RE_GOL.match(czlon) or _RE_SOT.match(czlon)
    zawodnik = _znajdz_zawodnika(m.group(1), statystyki.get("zawodnicy") or {}) if m else None
    if not m or not zawodnik or not zawodnik.get("zagral"):
        return None
    if czlon.startswith("GOL:"):
        return int(zawodnik["gole"] > 0)
    return _porownaj(zawodnik["sot"], m.group(2), _na_liczbe(m.group(3)))


def powod_nierozliczalny(actual_result) -> str | None:
    """Zwraca powod, dla ktorego wyniku NIE da sie uczciwie rozliczyc, albo None.

    Standardowe rynki (1X2, Over/Under, BTTS) rozliczaja sie PO 90 MINUTACH, a zapis
    w rodzaju "2-1aet" niesie wynik po dogrywce — regulaminowego w nim nie ma.

    Kuszace "skoro byla dogrywka, to po 90 minutach byl remis" jest ZAWODNE:
    w dwumeczu dogrywke wymusza remis w DWUMECZU, wiec sam mecz mogl skonczyc sie
    1-0. Zgadywanie dawaloby ciche przeklamania w statystykach modelu — a to
    wlasnie one sa jedynym produktem tego systemu.

    UWAGA: brak wyniku ("" / None) to NIE to samo. Tam po prostu jeszcze nie wiemy;
    tutaj wiemy i wiemy, ze sie nie da.
    """
    if actual_result is None:
        return None
    if isinstance(actual_result, (tuple, list)):
        return None                      # krotka to czyste bramki, bez adnotacji
    tekst = str(actual_result).strip()
    if not tekst:
        return None
    if _KARNE.search(tekst):
        return "karne"
    if _DOGRYWKA.search(tekst):
        return "dogrywka"
    return None


# Total goli meczu — zakotwiczony od poczatku do konca. Wszystko inne z OVER/UNDER
# (rozne, kartki, druzyna z nazwy, "1X OVER 1.5") jest nierozliczalne: fail-closed
# zamiast rozliczenia jako total goli (G-utils-2, przeglad Gemini 18.12).
_RE_TOTAL_GOLI = re.compile(
    rf"^(?:(?:GOLE|GOLI|GOALS?|TOTAL)\s+)?(OVER|UNDER)\s*\+?({_LICZBA})"
    r"(?:\s+(?:GOLE|GOLI|GOALS?))?$"
)
# Sufiks pewnosci doklejany przez bet_builder: "(Szansa: 65%)".
_SUFIKS_SZANSY = re.compile(r"\s*\(\s*SZANSA[^)]*\)\s*$")
# Opis 1X2 w nawiasie bez liczb i bez kwalifikatorow zmieniajacych rynek.
_KWALIFIKATOR_NIE_1X2 = re.compile(r"\d|DNB|DO ZERA|AWANS|HANDICAP|HCP|ZWROT")
# Rynek inny niz gole schowany w nawiasie: "OVER 9.5 (rozne)" — po zdjeciu nawiasu
# wygladalby jak total goli (Sourcery, PR #148).
_NAWIAS_NIE_GOLE = re.compile(
    r"\([^)]*(KARTK|ROŻN|ROZN|RZUT|CORNER|CARD|STRZA|SHOT|FAUL|SPAL|OFFSIDE)"
)

_PREFIKS_NIE_TOTAL = re.compile(
    r"^(1|2|X|GOSPODARZ|GOŚĆ|GOSC|GOŚCIE|GOSCIE|KARTKI|KARTKA|ROŻNE|ROZNE|RZUTY|"
    r"CORNERS?|CARDS?)\b"
)


def oblicz_tip_correct(ai_tip: str, actual_result,
                       statystyki: dict | None = None) -> int | None:
    """
    Oblicza czy typ był trafiony na podstawie wyniku meczu.
    Obsługuje formaty: str ("2-1"), tuple (2, 1) oraz list [2, 1].
    Opcjonalny sufiks wyniku połowy: "2-1;HT:1-0" — wymagany tylko przez
    rynki half-time (np. GG2H); pozostałe rynki parsują samo FT i działają
    identycznie z sufiksem lub bez niego.
    `statystyki` (z espn_stats) odblokowuje rynki rożnych / GOL / SOT; bez nich
    takie człony dają None (noga zostaje do ręcznego rozliczenia).
    """
    if not actual_result:
        return None

    # NOWOŚĆ: Obsługa krotek i list (naprawa błędu AttributeError)
    if isinstance(actual_result, (tuple, list)):
        try:
            actual_result = f"{actual_result[0]}-{actual_result[1]}"
        except (IndexError, TypeError):
            log.warning("Wynik jako %s nie ma dwoch elementow (%r) — noga zostaje"
                        " NIEROZLICZONA", type(actual_result).__name__, actual_result)
            return None

    actual_result = str(actual_result)
    tip  = (ai_tip or "").strip().upper()

    # Dogrywka/karne: wynik ISTNIEJE, ale nie da sie z niego uczciwie rozliczyc rynkow
    # 90-minutowych. Wczesniej zachowanie zalezalo od ZAPISU zrodla: "2-1aet" dawalo
    # None (limbo do czasu VOID po 10 dniach), a "2-1 (AET)" bylo rozliczane jako
    # wygrana gospodarza — mimo ze po 90 minutach mogl byc remis. Ten sam mecz,
    # dwa rozne werdykty. Teraz oba traktowane tak samo i GLOSNO.
    powod = powod_nierozliczalny(actual_result)
    if powod:
        log.warning("Wynik '%s' (%s) nie pozwala rozliczyc typu '%s' — "
                    "rynki 90-minutowe wymagaja wyniku regulaminowego",
                    actual_result, powod, ai_tip)
        return None

    # Typ zlozony — "BB: 1 + Over 1.5", "BTTS & OVER 2.5" — to KONIUNKCJA czlonow.
    # Nierozpoznany czlon blokuje rozliczenie calej nogi (None), wiec `czy_rozliczalny`
    # mowi prawde. Rekursja dostaje ORYGINALNY actual_result (z sufiksem HT).
    bb = tip.startswith("BB:") or tip.startswith("BB ")
    czlony = _rozbij_typ(tip[3:] if bb else tip)
    if bb or len(czlony) > 1:
        if not czlony:
            return None
        wyniki = [oblicz_tip_correct(c, actual_result, statystyki) for c in czlony]
        # Kleene AND: przegrany czlon przesadza nogę nawet gdy inny jest nierozpoznany.
        if 0 in wyniki:
            return 0
        if None in wyniki:
            return None
        return 1

    # Rynki statystyczne (rożne, GOL, SOT) — wymagają `statystyki`.
    if _RE_ROGI.match(tip) or _RE_GOL.match(tip) or _RE_SOT.match(tip):
        return _rozlicz_statystyczny(tip, statystyki)

    # Rynek polowy: brak oceny po polowie → nierozliczalny (patrz `_POLOWA`).
    if _POLOWA.search(tip):
        log.warning("Typ %r dotyczy polowy meczu — brak oceny, noga zostaje"
                    " NIEROZLICZONA", ai_tip)
        return None

    # Wydziel sufiks HT (";HT:hh-ha") — reszta (FT) parsowana jak dotychczas.
    ht_home = ht_away = None
    if ";HT:" in actual_result:
        actual_result, ht_part = actual_result.split(";HT:", 1)
        ht_clean = ht_part.strip().replace("–", "-")
        ht_parts = ht_clean.split("-")
        try:
            ht_home = int(ht_parts[0].strip())
            ht_away = int(ht_parts[1].strip())
        except (ValueError, IndexError):
            log.warning("Sufiks HT nie do sparsowania (%r) — rynki pierwszej polowy"
                        " zostaja NIEROZLICZONE, rynki FT licza sie normalnie", ht_part)
            ht_home = ht_away = None

    # Upewniamy się, że res jest stringiem przed strip()
    res = str(actual_result).strip()

    # Spróbuj sparsować wynik bramkowy
    home_g = away_g = None
    if ("-" in res or "\u2013" in res) and res not in ("1", "X", "2"):
        # Usuń informacje o karnych lub dogrywce np. "2-1 (AET)"
        res_clean = re.sub(r"\(.*?\)", "", res).strip()
        parts = res_clean.replace("–", "-").split("-")
        try:
            home_g = int(parts[0].strip())
            away_g = int(parts[1].strip())
        except (ValueError, IndexError):
            # To jest DOKLADNIE ten ksztalt, ktory 28.08 zatrzymal 218 wierszy
            # w kolejce dziennika: format wyniku, ktorego nie umiemy przeczytac,
            # znikal bez sladu i wpis wracal do kolejki w nieskonczonosc.
            log.warning("Wynik %r nie ma formatu 'g-a' — noga zostaje NIEROZLICZONA;"
                        " jesli ten format sie powtarza, brakuje mu obslugi", res)

    # Wyznacz wynik 1/X/2 z bramek
    if home_g is not None and away_g is not None:
        if home_g > away_g:
            match_result = "1"
        elif home_g == away_g:
            match_result = "X"
        else:
            match_result = "2"
        total_goals = home_g + away_g
        btts        = home_g > 0 and away_g > 0
    elif res in ("1", "X", "2"):
        match_result = res
        total_goals  = None
        btts         = None
    else:
        return None

    # Sprawdź typ
    if tip in ("1", "X", "2"):
        return 1 if match_result == tip else 0

    # "[wynik] & gol w każdej połowie" (GG2H) — wynik 1X2 ORAZ ≥1 gol w 1. poł.
    # ORAZ ≥1 gol w 2. poł. (semantyka Superbet). Wymaga danych HT — brak → None.
    gg2h = re.match(r"^(1|X|2)\s*&\s*GG2H$", tip)
    if gg2h:
        if match_result is None or ht_home is None or ht_away is None:
            return None
        if home_g is None or away_g is None:
            return None
        if match_result != gg2h.group(1):
            return 0
        ht_total = ht_home + ht_away
        sh_total = (home_g + away_g) - ht_total
        return 1 if (ht_total >= 1 and sh_total >= 1) else 0

    if tip == "1X":
        return 1 if match_result in ("1", "X") else 0

    if tip == "X2":
        return 1 if match_result in ("X", "2") else 0

    if tip == "12":
        return 1 if match_result in ("1", "2") else 0

    # Gole drużyny: "1 OVER 0.5" = gospodarz strzeli >0.5 (1+) goli, "2 UNDER 1.5" = gość <1.5 itd.
    # Sufiks "(Szansa: 72%)" doklejany przez bet_builder jest odcinany przed dopasowaniem.
    tip_bez_nawiasu = re.sub(r"\(.*?\)", "", tip).strip()
    team_goals = re.match(rf"^(1|2)\s+(OVER|UNDER)\s+({_LICZBA})$", tip_bez_nawiasu)
    if team_goals:
        if home_g is None or away_g is None:
            return None
        side, direction, val = (team_goals.group(1), team_goals.group(2),
                                _na_liczbe(team_goals.group(3)))
        goals = home_g if side == "1" else away_g
        if direction == "OVER":
            return 1 if goals > val else 0
        return 1 if goals < val else 0

    # Gole druzyny w zapisie POLSKIM: "GOSPODARZ STRZELI 0.5+" / "GOŚĆ STRZELI 1.5+".
    # Tak generuje je `bet_builder.py` (linie 150-154) — a rozliczanie znalo tylko
    # zapis "GOSPODARZ OVER 0.5" nizej. Dwa slowniki, obslugiwany jeden, wiec typ
    # na ten rynek NIGDY nie dostawal `tip_correct`: nie liczyl sie jako rozliczony,
    # nie wchodzil do statystyk trafnosci i NIE STAWAL SIE LEKCJA w petli uczenia.
    # W bazie lezala predykcja #8 z gotowym wynikiem "2-0" i pustym tip_correct.
    #
    # "strzeli 0.5+" = WIECEJ NIZ 0.5 gola, czyli co najmniej jeden — identycznie
    # jak "OVER 0.5". Zapis z plusem to konwencja bukmacherska.
    # Sufiks "(Szansa: 78%)" doklejany przez bet_builder jest odcinany.
    team_pl = re.match(
        rf"^(GOSPODARZ|GOŚCIE|GOSCIE|GOŚĆ|GOSC)\s+STRZEL\w*\s+({_LICZBA})\+?$",
        tip_bez_nawiasu,
    )
    if team_pl:
        if home_g is None or away_g is None:
            return None
        strona, val = team_pl.group(1), _na_liczbe(team_pl.group(2))
        goals = home_g if strona == "GOSPODARZ" else away_g
        return 1 if goals > val else 0

    # Gole druzyny nazwane (BetBuilder): "GOSPODARZ OVER 0.5" / "GOŚĆ OVER 1.5".
    # MUSI byc przed generycznym Over/Under (ten liczy TOTAL, nie gole druzyny).
    team_named = re.match(
        rf"^(GOSPODARZ|GOŚĆ|GOSC|GOŚCIE|GOSCIE)\s+(OVER|UNDER)\s+({_LICZBA})$",
        tip_bez_nawiasu,
    )
    if team_named:
        if home_g is None or away_g is None:
            return None
        side, direction, val = (team_named.group(1), team_named.group(2),
                                _na_liczbe(team_named.group(3)))
        goals = home_g if side == "GOSPODARZ" else away_g
        if direction == "OVER":
            return 1 if goals > val else 0
        return 1 if goals < val else 0

    # Over/Under (total goli). Tip z prefiksem strony/druzyny albo nieznanego rynku
    # (kartki, rozne) NIE jest totalem goli — nierozliczalny zamiast blednie rozliczony.
    if ("OVER" in tip or "UNDER" in tip) and _PREFIKS_NIE_TOTAL.match(tip_bez_nawiasu):
        return None
    if "OVER" in tip or "UNDER" in tip:
        if total_goals is None: return None
        try:
            val_match = re.search(f"({_LICZBA})", tip_bez_nawiasu)
            if val_match and (not _RE_TOTAL_GOLI.match(tip_bez_nawiasu)
                              or _NAWIAS_NIE_GOLE.search(tip)):
                log.warning("Typ %r ma OVER/UNDER, ale nie jest totalem goli meczu"
                            " — noga zostaje NIEROZLICZONA", tip)
                return None
            if not val_match:
                # CICHY POWROT, ktorego audyt `except` nie widzi, bo to nie handler.
                # Typ OVER/UNDER bez progu liczbowego generujemy MY — to blad po
                # naszej stronie, nie w danych z zewnatrz.
                log.warning("Typ %r nie zawiera progu liczbowego — to NASZ typ,"
                            " wiec blad jest po stronie generowania; noga zostaje"
                            " NIEROZLICZONA", tip)
                return None
            val = _na_liczbe(val_match.group(1))
            if "OVER" in tip:
                return 1 if total_goals > val else 0
            else:
                return 1 if total_goals < val else 0
        except (AttributeError, ValueError) as e:
            # Straz na wypadek zmiany wzorca wyzej. Przy obecnym `if not val_match`
            # ten handler jest NIEOSIAGALNY — sprawdzone testem 28.08.
            log.warning("Nie umiem odczytac progu z typu %r (%s: %s) — noga zostaje"
                        " NIEROZLICZONA", tip, type(e).__name__, e)
            return None

    # BTTS
    if tip == "BTTS":
        if btts is None: return None
        return 1 if btts else 0
    if tip in ("BTTS NO", "NO BTTS", "BTTS NIE", "NIE BTTS"):
        if btts is None: return None
        return 1 if not btts else 0

    # Handicap europejski: "1 (-1.5)" / "2 (+1.5)" — wygrana po doliczeniu handicapu,
    # remis po korekcie = przegrana (wariant europejski, bez zwrotu).
    tip_bez_szansy = _SUFIKS_SZANSY.sub("", tip)
    hcp = re.match(r"^(1|2)\s*\(\s*([+-]?\d+(?:[.,]\d+)?)\s*\)$", tip_bez_szansy)
    if hcp:
        if home_g is None or away_g is None:
            return None
        side, line = hcp.group(1), _na_liczbe(hcp.group(2))
        if side == "1":
            return 1 if (home_g + line) > away_g else 0
        return 1 if (away_g + line) > home_g else 0

    # Nazwane handicapy z BetBuilder (betbuilder_rules._PREDYKATY) — by combo "BB: ..." z nimi
    # bylo rozliczalne. Semantyka 1:1 z regulami: -1 Gospodarz = wygrana o 2+, +1 Gosc = h-a<=1.
    if tip == "HANDICAP -1 GOSPODARZ":
        if home_g is None or away_g is None:
            return None
        return 1 if (home_g - away_g) >= 2 else 0
    if tip == "HANDICAP +1 GOŚĆ":
        if home_g is None or away_g is None:
            return None
        return 1 if (away_g + 1) >= home_g else 0

    # Parzysta / nieparzysta liczba goli (0 = parzysta)
    if tip in ("PARZYSTE", "EVEN"):
        if total_goals is None: return None
        return 1 if total_goals % 2 == 0 else 0
    if tip in ("NIEPARZYSTE", "ODD"):
        if total_goals is None: return None
        return 1 if total_goals % 2 == 1 else 0

    # Dokładny wynik: "WYNIK 2:1" lub "2:1" — bramki dom:gość muszą się zgadzać dokładnie.
    cs = re.match(r"^(?:WYNIK\s+)?(\d+)\s*:\s*(\d+)$", tip)
    if cs:
        if home_g is None or away_g is None:
            return None
        return 1 if (home_g == int(cs.group(1)) and away_g == int(cs.group(2))) else 0

    # Multigoal: "MULTIGOAL 2-3" — łączna liczba goli w przedziale [lo, hi] włącznie.
    mg = re.match(r"^MULTIGOAL\s+(\d+)\s*-\s*(\d+)$", tip)
    if mg:
        if total_goals is None:
            return None
        lo, hi = int(mg.group(1)), int(mg.group(2))
        return 1 if lo <= total_goals <= hi else 0

    # Rozwlekły zapis 1X2 z opisem słownym: "2 (wygrana gościa)", "1 (wygrana
    # gospodarza)", "X (remis)" — to samo co samo "1"/"X"/"2", tylko ubrane w
    # slownictwo modelu jezykowego. Dokladny wiersz z produkcji: predykcja #249,
    # typ "2 (wygrana gościa)" + wynik "0-3", zapisana z tip_correct=NULL na
    # zawsze (patrz `uzupelnij_tip_correct` w core/backtest.py).
    #
    # Umieszczone celowo na SAMYM KONCU, po wszystkich bardziej specyficznych
    # formatach z nawiasem (m.in. handicap europejski "1 (-1.5)" wyzej) — dzieki
    # temu regula jest wazka i nie przechwytuje niczego, co juz ma wlasna,
    # bardziej szczegolowa obsluge.
    opisowy = re.match(r"^([1X2])\s*\((.*)\)$", tip_bez_szansy) or (
        re.match(r"^([1X2])()$", tip_bez_szansy) if tip_bez_szansy != tip else None)
    if opisowy and not _KWALIFIKATOR_NIE_1X2.search(opisowy.group(2)):
        return 1 if match_result == opisowy.group(1) else 0

    return None
