"""core/alarmy_jakosci.py — alarmy KOŃCOWE: czy produkcja liczy to, co mierzymy.

`pipeline-health` pytał dotąd, czy coś POWSTAJE: predykcje, rozliczenia, kupony
System. Wszystkie trzy świeciły zielono, kiedy:

    * Poisson liczył 28% ocen, resztę fallback Bzzoiro-ML (do 10.09);
    * `model_log.lambda_h` była pusta w 1231 z 1231 wierszy (do 10.09);
    * team-news był martwy na trzech poziomach naraz (do 07.09);
    * CLV nie powstało ani razu w historii, a Over/Under nie dostawał kursu
      zamknięcia nigdy (do 10.09).

Każda z tych awarii miała zielone testy jednostkowe. Decyzja 10.09: zamiast
dokładać kolejne, pytamy bazę produkcyjną o SKUTEK — tak jak reszta monitora.

PROGI SĄ CELOWO NISKIE i każdy ma minimalną próbę: alarm łapie ZAPAŚĆ, nie
wahanie dnia. Przerwa reprezentacyjna daje kilka ocen i żadnej z Poissona —
to nie awaria. Szum zabija alarm tak samo skutecznie jak cisza.

SQL bez `?` poza parametrami i bez `%`: `utils.db._Conn._fix` zamienia każdy
znak zapytania na `%s`, a `%` psuje formatowanie psycopg2. Stąd `COUNT(x)`
zamiast operatora jsonb `?` i `= ANY(?)` zamiast `LIKE`.
"""
from __future__ import annotations

import logging
import os
from datetime import date

logger = logging.getLogger(__name__)

# Ta sama nazwa co `core.daily_phases.FLAGA_TEAM_NEWS` (pilnuje test). Nie importujemy
# stamtąd, bo daily_phases ciągnie pół potoku do endpointu monitora.
FLAGA_TEAM_NEWS = "FOOTSTATS_TEAM_NEWS"

# Poisson: w 24h co najmniej 20 ocen, z czego mniej niż 20% z Poissona = zapaść.
# Zmierzone przed naprawą nazw: 16-36% dziennie, po naprawie ~42% na parach
# z sierpnia. 20% łapie powrót do "Poisson nie działa" (pyarrow, dataset),
# a nie dzień z egzotycznymi ligami.
PROG_POKRYCIA_POISSONA = 0.20
MIN_OCEN_POKRYCIA = 20

# λ w dzienniku: przy 10+ ocenach Poissona ZERO z λ to regres zapisu, nie pech.
MIN_OCEN_POISSONA_LAMBDA = 10

# Team-news: okno 72h, bo wzbogacamy tylko kandydatów (1-6 dziennie) i bywa
# dzień bez żadnego (08.09: 0 na 42 oceny). Trzy dni zera przy 30+ ocenach = martwy.
MIN_OCEN_TEAM_NEWS = 30

# CLV: 10 dni, żeby dociąganie zaległe (`core/clv_zalegle`, okno 7 dni) zdążyło.
MIN_NOG_CLV = 20

# Dataset w obrazie: odświeżenie robi co poniedziałek PR, który ktoś musi scalić.
# 24.12.2026 leżał od 16.11 i Poisson liczył z historii kończącej się 08.11, bez
# żadnego sygnału. Trzy tygodnie = dwa przegapione odświeżenia; w zbiorze są ligi
# zimowe i letnie, więc przerwa jednych nie zatrzymuje daty.
MAX_WIEK_DATASETU_DNI = 21

# Kluby nierozpoznane: mamy historię ligi, a klub nie dostaje Poissona. Tak wygląda
# inna pisownia nazwy w Bzzoiro i w historii. Do 24.12.2026 omijało to 21% ocen, a
# pokrycie ogólne (alarm wyżej) było w normie. Symulacja po naprawie, sześć okien od
# października: najwyżej 5 klubów (beniaminkowie i baraże nie mają historii).
MIN_NIEROZPOZNANYCH_KLUBOW = 6
# Oceny sprzed wdrożenia #178 mówią o usterce już naprawionej i dawałyby fałszywy
# alarm do dwóch tygodni. Po 08.01.2027 granica nic nie zmienia i można ją usunąć.
KLUBY_LICZONE_OD = "2026-12-25"


def _liczba(wiersz, klucz: str) -> int:
    """Wartość z wiersza jako int; brak klucza albo NULL = 0.

    Wiersz bez oczekiwanych kolumn to w praktyce atrapa innego testu albo
    zmieniony schemat — liczymy go jako zero, a nie wybuchamy KeyError-em,
    bo wyjątek tutaj zamieniłby się w fałszywy alarm "baza nie odpowiada".
    """
    if not isinstance(wiersz, dict):
        return 0
    return int(wiersz.get(klucz) or 0)


def _typy_z_kursem_zamkniecia() -> list[str]:
    from footstats.scrapers.closing_odds import _TYP_NA_KURS

    return sorted(_TYP_NA_KURS)


def wiek_datasetu_dni(dzis: date | None = None) -> int | None:
    """Ile dni ma najnowszy mecz w datasecie z obrazu; None = nie da się odczytać."""
    import pandas as pd

    from footstats.data.historical_loader import sciezka_pelnego

    try:
        ostatni = pd.to_datetime(pd.read_parquet(sciezka_pelnego(), columns=["date"])["date"]).max()
    except (OSError, ImportError, KeyError, ValueError) as e:
        logger.warning("Nie da się odczytać wieku datasetu: %s", e)
        return None
    if pd.isna(ostatni):
        return None
    return ((dzis or date.today()) - ostatni.date()).days


def sprawdz_wiek_datasetu() -> tuple[list[str], int | None]:
    """Alarm, gdy historia meczów w obrazie jest stara albo nieczytelna."""
    wiek = wiek_datasetu_dni()
    if wiek is None:
        return ["dataset meczów w obrazie jest pusty albo nieczytelny — Poisson nie ma historii"], None
    if wiek > MAX_WIEK_DATASETU_DNI:
        return [
            f"dataset meczów kończy się {wiek} dni temu (próg {MAX_WIEK_DATASETU_DNI})"
            " — scal PR z odświeżeniem danych i przebuduj obraz"
        ], wiek
    return [], wiek


def nierozpoznane_kluby(conn) -> list[str]:
    """Kluby z lig obecnych w datasecie, których dwie ostatnie oceny ominęły Poissona.

    Dwie OSTATNIE, nie całe 14 dni: stara dobra ocena maskowałaby świeżą regresję.
    Ligi z listy, nie z odsetka Poissona: przy wielu nierozpoznanych klubach naraz
    odsetek spada i cała liga wypadałaby z kontroli (Grecja: 6%).
    Naprawa: alias w `core/poisson._ALIASY_HISTORII`.
    """
    from footstats.config import LIGI_DATASET_ALIASY

    ligi = sorted({alias for aliasy in LIGI_DATASET_ALIASY.values() for alias in aliasy})
    wiersze = conn.execute(
        "WITH oceny AS ("
        "  SELECT id, league, team_home, team_away, created_at,"
        "   CASE WHEN model_source = 'poisson-dc' THEN 1 ELSE 0 END AS pois"
        "  FROM model_log WHERE created_at > NOW() - INTERVAL '14 days'"
        "   AND created_at >= ? AND league = ANY(?)),"
        " kluby AS (SELECT id, league, team_home AS klub, created_at, pois FROM oceny"
        "  UNION ALL SELECT id, league, team_away AS klub, created_at, pois FROM oceny),"
        " ostatnie AS (SELECT league, klub, pois, ROW_NUMBER() OVER ("
        "   PARTITION BY league, klub ORDER BY created_at DESC, id DESC) AS nr FROM kluby)"
        " SELECT klub, league FROM ostatnie WHERE nr <= 2"
        " GROUP BY klub, league HAVING COUNT(*) = 2 AND SUM(pois) = 0"
        " ORDER BY league, klub",
        (KLUBY_LICZONE_OD, ligi),
    ).fetchall()
    return [f"{w['klub']} ({w['league']})" for w in wiersze]


def sprawdz_jakosc(conn) -> tuple[list[str], dict]:
    """Zwraca `(powody_alarmu, metryki)`. Pusta lista powodów = zdrowo."""
    powody: list[str] = []

    oceny = conn.execute(
        "SELECT COUNT(*) AS n,"
        " SUM(CASE WHEN model_source = 'poisson-dc' THEN 1 ELSE 0 END) AS pois,"
        " SUM(CASE WHEN model_source = 'poisson-dc' AND lambda_h IS NOT NULL"
        "     THEN 1 ELSE 0 END) AS pois_lambda"
        " FROM model_log WHERE created_at > NOW() - INTERVAL '24 hours'"
    ).fetchone()
    n24, pois, pois_lambda = (_liczba(oceny, k) for k in ("n", "pois", "pois_lambda"))
    pokrycie = pois / n24 if n24 else None

    if n24 == 0:
        powody.append(
            "model_log: zero nowych ocen w 24h — final mógł się nie wykonać "
            "(albo dzień bez meczów z whitelisty, np. przerwa reprezentacyjna)"
        )
    if n24 >= MIN_OCEN_POKRYCIA and pokrycie is not None and pokrycie < PROG_POKRYCIA_POISSONA:
        powody.append(
            f"Poisson policzył {pois} z {n24} ocen w 24h ({pokrycie:.0%}, próg "
            f"{PROG_POKRYCIA_POISSONA:.0%}) — reszta idzie na fallback Bzzoiro-ML"
        )
    if pois >= MIN_OCEN_POISSONA_LAMBDA and pois_lambda == 0:
        powody.append(
            f"λ nie trafia do dziennika: 0 z {pois} ocen Poissona w 24h ma lambda_h"
        )

    tn_wiersz = conn.execute(
        "SELECT COUNT(*) AS n,"
        " COUNT(absencje_pewne_home) + COUNT(absencje_pewne_away) AS tn,"
        " SUM(CASE WHEN model_source = 'poisson-dc' THEN 1 ELSE 0 END) AS pois,"
        " COUNT(p_dcmle_home) AS z_dcmle, COUNT(p_kursy_home) AS z_kursy"
        " FROM model_log WHERE created_at > NOW() - INTERVAL '72 hours'"
    ).fetchone()
    n72, team_news = _liczba(tn_wiersz, "n"), _liczba(tn_wiersz, "tn")

    # Cień (DC-MLE, kursy) nie wpływa na typy, więc jego śmierci nie widać nigdzie
    # indziej — a pomiar przełączenia ramienia potrzebuje 400 kompletnych wierszy.
    # Okno 72 h, bo w dzień samych pucharów DC-MLE słusznie milczy (pary z dwóch lig).
    z_dcmle, z_kursy = _liczba(tn_wiersz, "z_dcmle"), _liczba(tn_wiersz, "z_kursy")
    if _liczba(tn_wiersz, "pois") >= MIN_OCEN_POISSONA_LAMBDA:
        martwe = [nazwa for nazwa, ile in (("DC-MLE", z_dcmle), ("kursy", z_kursy)) if ile == 0]
        if martwe:
            powody.append(
                f"cień modelu nie zapisuje się do dziennika ({', '.join(martwe)}):"
                f" 0 z {n72} ocen w 72h"
            )

    # Wyłączony kanał to decyzja, nie awaria. 01.12.2026 FotMob postawił Cloudflare
    # Turnstile (401/403) — flagę zgaszono, a alarm wyjący codziennie o tym samym
    # zagłuszałby resztę. Flaga musi być spójna w API i obu jobach (docstring
    # `_wzbogac_team_news`), więc API widzi tę samą wartość co potok.
    team_news_wlaczony = os.getenv(FLAGA_TEAM_NEWS) == "1"
    if team_news_wlaczony and n72 >= MIN_OCEN_TEAM_NEWS and team_news == 0:
        powody.append(
            f"team-news nie wzbogacił żadnej z {n72} ocen od 72h — sprawdź FotMob"
            " i flagę FOOTSTATS_TEAM_NEWS na jobach"
        )

    # Tylko typy, dla których CSV football-data W OGÓLE notuje cenę — BTTS czy
    # podwójna szansa nie dostaną kursu nigdy i zaniżałyby proporcję.
    clv = conn.execute(
        "SELECT COUNT(*) AS mapowalne, COUNT(e->>'clv_closing') AS z_clv"
        " FROM coupons c CROSS JOIN LATERAL jsonb_array_elements(c.legs_json::jsonb) AS e"
        " WHERE c.status IN ('WON', 'LOST')"
        "   AND c.created_at > NOW() - INTERVAL '10 days'"
        "   AND UPPER(TRIM(e->>'tip')) = ANY(?)",
        (_typy_z_kursem_zamkniecia(),),
    ).fetchone()
    mapowalne, z_clv = _liczba(clv, "mapowalne"), _liczba(clv, "z_clv")
    if mapowalne >= MIN_NOG_CLV and z_clv == 0:
        powody.append(
            f"CLV: żadna z {mapowalne} rozliczonych nóg z 10 dni nie ma kursu"
            " zamknięcia — sprawdź football-data.co.uk i krok `clv_zalegle`"
        )

    nierozpoznane = nierozpoznane_kluby(conn)
    if len(nierozpoznane) >= MIN_NIEROZPOZNANYCH_KLUBOW:
        powody.append(
            f"Poisson nie rozpoznaje {len(nierozpoznane)} klubów z lig, które zna"
            f" (inna pisownia nazwy?): {', '.join(nierozpoznane[:8])}"
        )

    metryki = {
        "oceny_24h": n24,
        "pokrycie_poissona": round(pokrycie, 3) if pokrycie is not None else None,
        "poisson_z_lambda": pois_lambda,
        "nierozpoznane_kluby": nierozpoznane,
        "cien_dcmle": z_dcmle,
        "cien_kursy": z_kursy,
        "oceny_72h": n72,
        "team_news_72h": team_news,
        "team_news_wlaczony": team_news_wlaczony,
        "clv_mapowalne": mapowalne,
        "clv_z_kursem": z_clv,
    }
    return powody, metryki
