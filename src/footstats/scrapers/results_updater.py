"""
results_updater.py – automatyczne pobieranie wyników zakończonych meczów.

Pobiera wyniki dla meczów z backtest.db (actual_result IS NULL, data < dziś)
korzystając z API-Football (api-sports.io, 100 req/dzień).

Użycie:
    python -m footstats.scrapers.results_updater          # aktualizuj pending
    python -m footstats.scrapers.results_updater --dry    # pokaż co by zaktualizował
    python -m footstats.scrapers.results_updater --dni 3  # cofnij się 3 dni
"""

import json
import os
import time
import logging
from datetime import date, datetime, timedelta
from dotenv import load_dotenv

from footstats.utils.betting import gole_90min_z_fixture
from footstats.utils.normalize import _norm_ascii, team_similarity

import requests

load_dotenv()
log = logging.getLogger(__name__)

API_BASE    = "https://v3.football.api-sports.io"
API_KEY_ENV = "APISPORTS_KEY"

# Ligi do sprawdzania w API-Football (id → czytelna nazwa)
_LIGI_IDS = {
    # Główne europejskie
    39:  "Premier League",
    40:  "Championship",
    78:  "Bundesliga",
    135: "Serie A",
    140: "La Liga",
    61:  "Ligue 1",
    88:  "Eredivisie",
    106: "Ekstraklasa",
    94:  "Primeira Liga",
    144: "Pro League",          # Belgia
    119: "Superliga",           # Dania
    179: "Scottish Premiership",
    197: "Super League",        # Grecja (Stoiximan Super League)
    203: "Super Lig",           # Turcja
    218: "Allsvenskan",         # Szwecja
    103: "Eliteserien",         # Norwegia
    113: "Veikkausliiga",       # Finlandia
    271: "Fortuna Liga",        # Czechy
    345: "SuperLiga",           # Serbia
    # Europejskie puchary
    2:   "Champions League",
    3:   "Europa League",
    848: "Conference League",
    # Ameryki
    13:  "Copa Libertadores",
    11:  "Copa Sudamericana",
    253: "MLS",
    71:  "Serie A",             # Brazylia — kolizja z ITA, obsługiwana przez fuzzy
    # Azja / Bliski Wschód
    307: "Saudi Pro League",
    # Afryka
    332: "NPFL",                # Nigeria Premier Football League
    # Bałkany / Europa Wschodnia
    172: "Parva Liga",          # Bułgaria
}

# Aliasy: alternatywne nazwy z DB → znormalizowana nazwa do fuzzy-match
_ALIASY: dict[str, str] = {
    "stoiximan super league": "super league",
    "trendyol super lig":     "super lig",
    "nigeria premier football league": "npfl",
    "europa league":          "europa league",
    "champions league":       "champions league",
    "conference league":      "conference league",
}


def _get_api_key() -> str | None:
    """Klucz API-Football przez bramkę — patrz `core.apisports_gate`.

    Bramka jest domyślnie ZAMKNIĘTA (konto zawieszone 2026-09-02), więc zwraca
    tu None i cała ta ścieżka degraduje do FlashScore / football-data, tak samo
    jak przy braku klucza. To nie jest awaria — patrz komunikaty niżej.
    """
    from footstats.core.apisports_gate import klucz

    return klucz()


def _naglowek_af(api_key: str | None) -> dict[str, str] | None:
    """Nagłówek autoryzacji AF albo None, gdy nie wolno wysłać zapytania.

    Drugie zabezpieczenie obok `_get_api_key`. Klucz bywa tu wstrzykiwany przez
    parametr (testy, `coupon_settlement`, `evening_agent`), więc sama bramka na
    odczycie klucza nie zamyka wszystkich dróg — a przy zawieszonym koncie każde
    wysłane zapytanie zbliża nas do blokady trwałej.
    """
    from footstats.core.apisports_gate import wlaczone

    if not api_key or not wlaczone():
        return None
    return {"x-apisports-key": api_key}


_norm = _norm_ascii
_similar = team_similarity


def _liga_ids_dla_nazwy(league_str: str) -> list[int]:
    """
    Zwraca listę league_id do sprawdzenia dla danej nazwy ligi z DB.
    Używa fuzzy-match zamiast exact-match aby obsłużyć warianty nazw.
    """
    # Ligi do śledzenia (tylko te będą odpytywane przez API w pierwszej kolejności)
    TRACKED_LEAGUES_NAMES = [
        'Premier League', 'La Liga', 'Bundesliga', 'Serie A',
        'Ligue 1', 'Ekstraklasa', 'Eredivisie', 'Primeira Liga'
    ]
    tracked_ids = [lid for lid, name in _LIGI_IDS.items() if name in TRACKED_LEAGUES_NAMES]

    if not league_str:
        return tracked_ids

    # Spróbuj alias
    normalized = _ALIASY.get(_norm(league_str), _norm(league_str))

    # Szukaj najlepszego dopasowania wśród znanych lig
    best_id: int | None = None
    best_score = 0.0
    for lid, lname in _LIGI_IDS.items():
        score = _similar(normalized, lname)
        if score > best_score:
            best_score = score
            best_id = lid

    if best_id is not None and best_score >= 0.55:
        if best_id in tracked_ids:
            return [best_id]

        log.debug("Liga '%s' (id=%d) znaleziona, ale nie jest w TRACKED_LEAGUES — pomijam API.", league_str, best_id)
        return []

    # Nieznana liga — nie marnujemy limitu API na strzelanie w ciemno
    log.debug("Nieznana liga '%s' (best=%.2f) — pomijam API.", league_str, best_score)
    return []


# Ile dni wstecz/wprzod pytamy API-Football.
#
# HISTORIA TEJ STALEJ. Darmowy plan wpuszczal wylacznie okno `dzis +/-1 dzien`
# i na wszystko poza nim zwracal odmowe:
#   "Free plans do not have access to this date, try from 2026-08-22 to 2026-08-24"
# Zapytanie o starsza date bylo WYDANYM requestem bez szans na odpowiedz —
# zmierzone 23.08 na rozliczeniu o 06:00: 21 kuponow z 14-15.08 zjadlo 42 ze 100
# dziennych zapytan. Stad prog 1.
#
# 2026-09-02: konto przeszlo na plan **Pro**. Okno dat zniknelo CALKOWICIE —
# zmierzone bezposrednio, `/fixtures?date=`:
#   2026-08-29 -> 1369 meczow    2026-03-01 -> 1096 meczow
#   2026-08-15 -> 1222 meczow    2025-05-01 ->  253 meczow
#   2026-07-01 ->  196 meczow    2020-08-01 ->  424 meczow   (errors: [] wszedzie)
#
# Budzet tez przestal byc waskim gardlem: 7500 req/dzien zamiast 100.
#
# Dlaczego 30, a nie „bez limitu": `coupon_settlement.VOID_AFTER_DAYS` i tak
# zamyka kupony po 10 dniach, a `HORYZONT_ZRODEL_DNI` konczy szukanie po 30.
# Prog ma odcinac zapytania BEZ SENSU, a nie te bez odpowiedzi — po Pro te dwa
# zbiory przestaly byc tym samym.
AF_HORYZONT_DNI = int(os.getenv("AF_HORYZONT_DNI", "30"))


def data_w_zasiegu_af(date_str: str, dzis: date | None = None) -> bool:
    """Czy API-Football w ogole odpowie na pytanie o te date.

    Data nie do sparsowania → False: takie zapytanie i tak dostaloby odmowe,
    wiec nie placimy za nie requestem.
    """
    try:
        dzien = datetime.fromisoformat(str(date_str)[:10]).date()
    except (TypeError, ValueError):
        log.warning("Data %r nie do sparsowania — pomijam zapytanie do API-Football.",
                    date_str)
        return False
    return abs((dzien - (dzis or date.today())).days) <= AF_HORYZONT_DNI


def _fetch_fixtures(api_key: str, league_id: int, date_str: str) -> list[dict]:
    """Pobiera fixtures z API-Football dla danej ligi i daty (YYYY-MM-DD)."""
    if not data_w_zasiegu_af(date_str):
        log.info("Data %s poza zasiegiem API-Football (prog %d dni) —"
                 " nie wydaje zapytania (liga=%s).", date_str, AF_HORYZONT_DNI, league_id)
        return []
    naglowki = _naglowek_af(api_key)
    if naglowki is None:
        return []
    try:
        r = requests.get(
            f"{API_BASE}/fixtures",
            headers=naglowki,
            params={"league": league_id, "date": date_str},
            timeout=15,
        )
        r.raise_for_status()
        return r.json().get("response", [])
    except (requests.RequestException, ValueError, KeyError) as e:
        log.warning("API-Football fixtures error (liga=%s, date=%s): %s", league_id, date_str, e)
        return []


def _fetch_fixtures_by_date(api_key: str, date_str: str) -> list[dict]:
    """Pobiera fixtures z API-Football dla całej daty, bez filtra ligi.

    Łapie mecze z lig poza _LIGI_IDS (np. eliminacje MŚ), dla których
    _liga_ids_dla_nazwy zwraca [] i wynik trafiałby tylko do FlashScore
    (bez statystyk: rożne, kartki).
    """
    if not data_w_zasiegu_af(date_str):
        log.info("Data %s poza zasiegiem API-Football (prog %d dni) —"
                 " nie wydaje zapytania.", date_str, AF_HORYZONT_DNI)
        return []
    naglowki = _naglowek_af(api_key)
    if naglowki is None:
        return []
    try:
        r = requests.get(
            f"{API_BASE}/fixtures",
            headers=naglowki,
            params={"date": date_str},
            timeout=15,
        )
        r.raise_for_status()
        return r.json().get("response", [])
    except (requests.RequestException, ValueError, KeyError) as e:
        log.warning("API-Football fixtures-by-date error (date=%s): %s", date_str, e)
        return []


def _fixture_to_result(fixture: dict, api_key: str = None) -> tuple[str, str, str, dict] | None:
    """
    Zwraca (home_name, away_name, wynik, stats) np. ("PSG", "Lyon", "2-1", {"xG": ...}).
    Zwraca None jeśli mecz nie jest ukończony.
    Gdy fixture ma dane półczasu (score.halftime) — dołącza sufiks ';HT:hh-ha'
    wymagany przez rynki half-time (np. "[wynik] & gol w każdej połowie").
    """
    status = fixture.get("fixture", {}).get("status", {}).get("short", "")
    if status not in ("FT", "AET", "PEN"):
        return None
    # AET/PEN: `goals` to wynik po dogrywce — rozliczamy 90 minutami (score.fulltime).
    gole = gole_90min_z_fixture(fixture)
    if gole is None:
        return None
    home_g, away_g = gole
    teams  = fixture.get("teams", {})
    home   = teams.get("home", {}).get("name", "")
    away   = teams.get("away", {}).get("name", "")

    wynik = f"{home_g}-{away_g}"
    halftime = fixture.get("score", {}).get("halftime", {})
    ht_h, ht_a = halftime.get("home"), halftime.get("away")
    if ht_h is not None and ht_a is not None:
        wynik += f";HT:{ht_h}-{ht_a}"

    # Pobierz statystyki jeśli mamy klucz
    match_id = fixture.get("fixture", {}).get("id")
    stats = {}
    if api_key and match_id:
        stats = _fetch_match_stats(api_key, match_id)

    return home, away, wynik, stats


def _fetch_statystyki_surowe(api_key: str, fixture_id: int) -> tuple[dict | None, int | None]:
    """Statystyki meczu z /fixtures/statistics: ({nazwa drużyny: {typ: wartość}}, pozostało).

    Wydzielone z `_fetch_match_stats`, bo backfill historyczny
    (`footstats.data.af_backfill`) potrzebuje SAMYCH statystyk. Doklejone tam
    `/fixtures/events` podwoiłoby koszt: kilka tysięcy meczów razy dwa, przy
    dobowym limicie 7500 dzielonym z produkcją.

    Drugi element to `x-ratelimit-requests-remaining` Z TEJ odpowiedzi. Zbiorczy
    licznik `/status` ma opóźnienie — po ~61 zapytaniach pokazywał +5, chwilę
    później +43 (zmierzone 2026-09-03) — więc backfill bramkujący się na nim
    przestrzeliłby limit i wywalił poranny job na HTTP 429. `None` znaczy
    „nagłówka nie było", nie „zero".
    """
    res: dict | None = {}
    pozostalo: int | None = None
    naglowki = _naglowek_af(api_key)
    if naglowki is None:
        return None, pozostalo
    try:
        r = requests.get(
            f"{API_BASE}/fixtures/statistics",
            headers=naglowki,
            params={"fixture": fixture_id},
            timeout=15,
        )
        r.raise_for_status()
        surowy_limit = r.headers.get("x-ratelimit-requests-remaining")
        if surowy_limit is not None:
            try:
                pozostalo = int(surowy_limit)
            except ValueError:
                # Nie połykamy po cichu: zmiana formatu nagłówka rozbroiłaby
                # jedyną wiarygodną bramkę budżetu, a nic by nie padło.
                log.warning("Naglowek limitu %r nie jest liczba — backfill traci"
                            " bramke budzetu na tej odpowiedzi", surowy_limit)
        for team_stat in r.json().get("response", []):
            t_name = team_stat.get("team", {}).get("name", "?")
            s_list = team_stat.get("statistics", [])
            res[t_name] = {s["type"]: s["value"] for s in s_list}
    except (requests.RequestException, KeyError, TypeError, ValueError) as e:
        # None, nie {}: zapytanie sie NIE UDALO, a to co innego niz "API
        # odpowiedzialo, ze statystyk nie ma". Backfill zapisuje trwaly slad
        # "brak_statystyk", zeby nie placic drugi raz — gdyby przejsciowe 429
        # albo zerwane polaczenie wygladalo tak samo jak pusta odpowiedz, jeden
        # zly kwadrans zatrulby dane na stale i zaden kolejny przebieg by tego
        # nie odkrecil.
        log.debug("Match stats error (id=%s): %s", fixture_id, e)
        return None, pozostalo
    return res, pozostalo


def _fetch_match_stats(api_key: str, fixture_id: int) -> dict:
    """Pobiera statystyki (strzały, rożne, kartki, possession) + timeline zdarzeń dla meczu."""
    res, _ = _fetch_statystyki_surowe(api_key, fixture_id)
    res = {} if res is None else res

    events = _fetch_match_events(api_key, fixture_id)
    if events:
        res["_events"] = events
    return res


def _fetch_match_events(api_key: str, fixture_id: int) -> list[dict]:
    """Pobiera oś czasu zdarzeń (gole, kartki, zmiany) z minutami dla meczu."""
    naglowki = _naglowek_af(api_key)
    if naglowki is None:
        return []
    try:
        r = requests.get(
            f"{API_BASE}/fixtures/events",
            headers=naglowki,
            params={"fixture": fixture_id},
            timeout=15,
        )
        r.raise_for_status()
        return [
            {
                "minute": e.get("time", {}).get("elapsed"),
                "team":   e.get("team", {}).get("name", "?"),
                "type":   e.get("type", "?"),
                "detail": e.get("detail", "?"),
                "player": e.get("player", {}).get("name", "?"),
            }
            for e in r.json().get("response", [])
        ]
    except (requests.RequestException, KeyError, TypeError, ValueError) as e:
        log.debug("Match events error (id=%s): %s", fixture_id, e)
        return []


def _znajdz_wynik(
    pending: dict,
    fixtures: list[dict],
    api_key: str = None,
    min_similarity: float = 0.70,
) -> tuple[str, dict] | None:
    """
    Dopasowuje pending mecz (team_home, team_away) do listy fixtures API.
    Zwraca (wynik, stats) lub None jeśli brak dopasowania.
    """
    ph = pending["team_home"]
    pa = pending["team_away"]

    # NAJLEPSZE dopasowanie, nie pierwsze powyzej progu (zmiana 2026-09-03).
    #
    # Klub potrafi miec sasiada dzielacego pierwszy czlon nazwy, a `team_similarity`
    # daje takiej parze 0.80 — czyli powyzej progu — bo strukturalnie wyglada
    # identycznie jak legalny skrot ("Legia" ~ "Legia Warszawa"):
    #
    #     AGF  vs  Aarhus         = 1.00   ten sam klub
    #     AGF  vs  Aarhus Fremad  = 0.80   INNY klub, 2. liga dunska
    #
    # Przy wyjsciu na pierwszym trafieniu o rozliczeniu decydowala KOLEJNOSC
    # fixture'ow w odpowiedzi dostawcy. Roznica wynikow jest jednoznaczna, wiec
    # wystarczy przejsc cala liste i wziac maksimum.
    #
    # To NIE jest obnizenie progu: kandydat ponizej `min_similarity` nadal odpada,
    # a brak kandydatow nadal daje None. Zmienia sie wylacznie rozstrzyganie
    # remisu miedzy kilkoma dopasowaniami — pilnuje tego
    # `test_ponizej_progu_dalej_nie_dopasowuje`.
    najlepszy: tuple[float, dict] | None = None

    for fix in fixtures:
        # Bez api_key: dopasowanie po nazwach nie moze kosztowac requestow HTTP
        # (statystyki to 2 zapytania na mecz) — pobieramy je dopiero dla zwyciezcy.
        parsed = _fixture_to_result(fix)
        if parsed is None:
            continue
        fh, fa, _wynik, _stats = parsed
        sim_h = _similar(ph, fh)
        sim_a = _similar(pa, fa)
        if sim_h < min_similarity or sim_a < min_similarity:
            continue
        # Slabsza strona decyduje o jakosci pary — dopasowanie jest tak dobre,
        # jak jego gorszy koniec.
        ocena = min(sim_h, sim_a)
        if najlepszy is None or ocena > najlepszy[0]:
            najlepszy = (ocena, fix)

    if najlepszy is None:
        return None
    pelny = _fixture_to_result(najlepszy[1], api_key)
    if pelny is None:
        return None
    return pelny[2], pelny[3]


# Ile razy wracamy do jednego meczu, zanim uznamy go za nieodzyskiwalny.
# Bez tego 82 rekordy, ktorych zadne zrodlo juz nie ma, skanowalyby sie
# przy KAZDYM przebiegu i zjadaly limit requestow przeznaczony na swieze mecze.
MAX_PROB_ROZLICZENIA = int(os.getenv("MAX_PROB_ROZLICZENIA", "5"))

# Ile zaleglych meczow bierzemy na jeden przebieg. Kolejka drenuje sie powoli,
# ale przewidywalnie, zamiast probowac wszystkiego naraz.
LIMIT_NADRABIANIA = int(os.getenv("LIMIT_NADRABIANIA", "15"))


def _data_meczu(pred: dict) -> "date | None":
    """Data meczu albo None, gdy wiersz ma smieciowa wartosc.

    Jeden zepsuty rekord nie moze zatrzymac rozliczania calej reszty — dlatego
    parsowanie jest tu, a nie w wyrazeniu listowym, gdzie wyjatek ubijal petle.
    """
    surowa = pred.get("match_date")
    if not surowa:
        return None
    try:
        return datetime.fromisoformat(str(surowa)[:10]).date()
    except (TypeError, ValueError):
        return None


def _wybierz_do_rozliczenia(
    pending_all: list[dict],
    dzis: "date",
    days_back: int,
    limit_nadrabiania: int = LIMIT_NADRABIANIA,
    max_prob: int = MAX_PROB_ROZLICZENIA,
) -> "tuple[list[dict], list[dict]]":
    """Dzieli oczekujace na (swieze okno, zaleglosci do nadrobienia).

    PO CO ISTNIEJE: wczesniej filtr brzmial `cutoff <= data < dzis`, czyli okno
    domkniete z OBU stron. Poniewaz przesuwa sie ono z data, mecz ktorego wynik
    nie pojawil sie w swoje `days_back` dni wypadal z zasiegu NA ZAWSZE.
    Produkcja 2026-08-14: 95 predykcji bez wyniku, mecze od 7 maja.

    Swieze okno idzie w calosci — biezacych rozliczen nie wolno dlawic limitem.
    Zaleglosci ida paczkami, od najnowszych (zrodla pamietaja swiezsze mecze,
    wiec ta kolejnosc daje najwiecej trafien na jeden request) i tylko dopoki
    nie wyczerpia `max_prob`.
    """
    cutoff = dzis - timedelta(days=days_back)
    swieze: list[dict] = []
    zalegle: list[tuple[date, dict]] = []

    for p in pending_all:
        data = _data_meczu(p)
        if data is None or data >= dzis:
            continue  # smieciowa data albo mecz jeszcze nierozegrany
        if data >= cutoff:
            swieze.append(p)
        elif int(p.get("settle_attempts") or 0) < max_prob:
            zalegle.append((data, p))

    zalegle.sort(key=lambda para: para[0], reverse=True)
    return swieze, [p for _, p in zalegle[:limit_nadrabiania]]


def update_pending(
    days_back: int = 2,
    dry_run: bool = False,
    verbose: bool = True,
) -> dict:
    """
    Główna funkcja: pobiera pending mecze z backtest.db i aktualizuje wyniki.

    Zwraca: {"updated": N, "not_found": M, "errors": K}
    """
    # Brak klucza NIE konczy sprawy: fallback FlashScore (`get_match_result`)
    # nie potrzebuje go wcale, a konto API-Football jest zawieszone od
    # 01.08.2026 — wiec to wlasnie scraper jest dzis jedyna dzialajaca droga.
    # Wczesniejsze wyjscie tutaj zatrzymywalo rozliczanie CALKOWICIE: predykcje
    # zostawaly z `tip_correct = NULL`, a raport mowil "0 zaktualizowanych",
    # czyli dokladnie to samo co "nie bylo czego rozliczac".
    api_key = _get_api_key()
    if not api_key:
        print("[ResultsUpdater] Brak APISPORTS_KEY — jade samym FlashScore"
              " (bez statystyk: rozne, kartki).")

    from footstats.core.backtest import get_pending_results, update_result, init_db
    init_db()
    pending_all = get_pending_results()

    today = datetime.now().date()
    swieze, nadrabiane = _wybierz_do_rozliczenia(pending_all, today, days_back)
    pending = swieze + nadrabiane

    if not pending:
        if verbose:
            print("[ResultsUpdater] Brak pending meczów do aktualizacji.")
        return {"updated": 0, "not_found": 0, "errors": 0}

    if verbose:
        print(f"[ResultsUpdater] Pending meczów do sprawdzenia: {len(pending)}"
              f" (świeże: {len(swieze)}, zaległe: {len(nadrabiane)})")
    if nadrabiane:
        # Zaległości to sygnał, że coś wcześniej nie zadziałało — cisza tutaj
        # wygląda identycznie jak "nie było czego rozliczać".
        log.warning("Nadrabianie zaległości: %d meczów spoza okna %d dni"
                    " (najstarszy: %s)", len(nadrabiane), days_back,
                    nadrabiane[-1].get("match_date", "?")[:10])

    # Grupuj po dacie żeby minimalizować requesty API
    dates_needed: set[str] = set()
    for p in pending:
        dates_needed.add(p["match_date"][:10])

    # Pobierz fixtures per data per liga (cache per (date, liga))
    fixtures_cache: dict[tuple, list] = {}
    espn_cache: dict[str, list] = {}
    req_count = 0

    stats = {"updated": 0, "not_found": 0, "errors": 0}
    nieznalezione: list[int] = []

    for p in pending:
        match_date = p["match_date"][:10]
        league_str = p.get("league", "")

        wynik_found = None
        stats_found: dict = {}

        # Źródło 0: fixtures API-Football dla całej daty (wszystkie ligi) — łapie
        # mecze z lig poza _LIGI_IDS (np. eliminacje MŚ) razem ze statystykami
        # (rożne, kartki), czego FlashScore fallback nie dostarcza.
        date_cache_key = ("__ALL__", match_date)
        if api_key and date_cache_key not in fixtures_cache and req_count < 75:
            fixtures_cache[date_cache_key] = _fetch_fixtures_by_date(api_key, match_date)
            req_count += 1
            time.sleep(0.5)

        if api_key:
            wynik_data = _znajdz_wynik(p, fixtures_cache.get(date_cache_key, []), api_key)
            if wynik_data:
                wynik_found, stats_found = wynik_data

        # Fuzzy-dopasowanie nazwy ligi do listy API-Football
        league_ids_to_try = ([] if (wynik_found or not api_key)
                             else _liga_ids_dla_nazwy(league_str))

        for league_id in league_ids_to_try:
            cache_key = (match_date, league_id)
            if cache_key not in fixtures_cache:
                if req_count >= 75:  # Limit 75 requestów (zostaw bufor 25)
                    if verbose:
                        print("[ResultsUpdater] Limit 75 requestów osiągnięty — przechodzę na Scraper.")
                    break
                fixtures_cache[cache_key] = _fetch_fixtures(api_key, league_id, match_date)
                req_count += 1
                time.sleep(0.5)  # rate limit

            wynik_data = _znajdz_wynik(p, fixtures_cache[cache_key], api_key)
            if wynik_data:
                wynik_found, stats_found = wynik_data
                break

        # ESPN: darmowe, bez klucza, wynik po 90 min (cache per data w espn_cache).
        # Import lokalny — coupon_settlement importuje ten moduł, więc na górze byłby cykl.
        if not wynik_found:
            from footstats.core.coupon_settlement import _get_matches_espn, _znajdz_wynik_fdb
            if match_date not in espn_cache:
                espn_cache[match_date] = _get_matches_espn(match_date)
            wynik_found = _znajdz_wynik_fdb(
                p["team_home"], p["team_away"], espn_cache[match_date]) or None
            if wynik_found:
                stats_found = {}  # ESPN daje sam wynik, bez statystyk

        # FALLBACK: Scraper jeśli API nie znalazło lub limit osiągnięty
        if not wynik_found:
            try:
                from footstats.scrapers.flashscore_results import get_match_result
                if verbose:
                    reason = "Limit API" if req_count >= 75 else "Brak w API"
                    print(f"  [SCRAPER FALLBACK] {p['team_home']} vs {p['team_away']} ({reason})...")

                wynik_found = get_match_result(p["team_home"], p["team_away"], match_date)
                if wynik_found:
                    stats_found = {}  # Scraper nie dostarcza pełnych statystyk xG
            except (OSError, ValueError, AttributeError) as e:
                log.debug("Fallback scraper error: %s", e)

        if wynik_found:
            if verbose:
                status = "DRY" if dry_run else "UPDATE"
                print(f"  [{status}] {p['team_home']} vs {p['team_away']} → {wynik_found} (+stats)")
            if not dry_run:
                try:
                    info = update_result(p["id"], wynik_found, stats_found)
                    stats["updated"] += 1
                    # Powiadomienie Telegram jeśli dostępne
                    try:
                        from footstats.utils.telegram_notify import send_wynik_update, telegram_dostepny
                        if telegram_dostepny():
                            send_wynik_update(
                                p["id"],
                                f"{p['team_home']} vs {p['team_away']}",
                                p.get("ai_tip", "?"),
                                wynik_found,
                                info.get("tip_correct"),
                            )
                    except (ImportError, OSError, RuntimeError):
                        pass
                except (OSError, ValueError, RuntimeError) as e:
                    log.error("Błąd update_result ID=%s: %s", p["id"], e)
                    stats["errors"] += 1
            else:
                stats["updated"] += 1
        else:
            if verbose:
                print(f"  [NOT FOUND] {p['team_home']} vs {p['team_away']} ({match_date})")
            stats["not_found"] += 1
            nieznalezione.append(p["id"])

    # Licznik prób podbijamy JEDNORAZOWO, po pętli: inaczej każdy mecz kosztuje
    # osobny UPDATE, a przy dziesiątkach zaległości to dziesiątki round-tripów.
    # Bez tego licznika nadrabianie krążyłoby w kółko po tych samych rekordach,
    # których żadne źródło już nie ma (produkcja 14.08: 82 z 95 nie do odzyskania).
    if nieznalezione and not dry_run:
        try:
            from footstats.core.backtest import zwieksz_probe_rozliczenia
            zwieksz_probe_rozliczenia(nieznalezione)
        except (OSError, ValueError, RuntimeError, ImportError) as e:
            log.warning("Nie udało się podbić licznika prób rozliczenia: %s", e)

    if verbose:
        print(f"\n[ResultsUpdater] Zaktualizowano: {stats['updated']} | "
              f"Nie znaleziono: {stats['not_found']} | "
              f"Błędy: {stats['errors']} | "
              f"Requesty API: {req_count}")
    return stats


def update_active_coupons(
    days_back: int = 3,
    dry_run: bool = False,
    verbose: bool = True,
) -> dict:
    """
    Zamyka ACTIVE kupony w tabeli coupons po zakończeniu meczów.

    Dla każdego kuponu:
      - pobiera wynik każdego leg'a z API-Football
      - ocenia tip (WIN/LOSE) używając tej samej logiki co backtest.py
      - jeśli WSZYSTKIE nogi ocenione → ustawia WIN lub LOSE
      - aktualizuje bankroll_state i bankroll_history przy WIN
    """
    api_key = _get_api_key()
    if not api_key:
        print("[CouponUpdater] Brak APISPORTS_KEY — pomijam aktualizację kuponów.")
        return {"closed": 0, "partial": 0, "errors": 0}

    from footstats.core.backtest import _connect, init_db
    from footstats.utils.betting import oblicz_tip_correct
    init_db()

    today = datetime.now().date()
    cutoff = today - timedelta(days=days_back)

    with _connect() as conn:
        rows = conn.execute(
            """SELECT id, legs_json, total_odds, stake_pln, match_date_first
               FROM coupons
               WHERE status = 'ACTIVE'
               AND match_date_first < ?
               AND (kupon_type IS NULL OR kupon_type <> 'manual')""",
            (today.isoformat(),)
        ).fetchall()

    if not rows:
        if verbose:
            print("[CouponUpdater] Brak aktywnych kuponów do rozliczenia.")
        return {"closed": 0, "partial": 0, "errors": 0}

    if verbose:
        print(f"[CouponUpdater] Aktywnych kuponów do sprawdzenia: {len(rows)}")

    # Jeden request na datę (bez filtra ligi — free plan API-Football tego wymaga)
    date_cache: dict[str, list] = {}
    req_count = 0
    stats = {"closed": 0, "partial": 0, "errors": 0}

    def _get_fixtures_for_date(date_str: str) -> list[dict]:
        nonlocal req_count
        if date_str in date_cache:
            return date_cache[date_str]
        if not data_w_zasiegu_af(date_str):
            log.info("Data %s poza zasiegiem API-Football (prog %d dni) —"
                     " nie wydaje zapytania.", date_str, AF_HORYZONT_DNI)
            date_cache[date_str] = []
            return []
        if req_count >= 80:
            date_cache[date_str] = []
            return []
        naglowki = _naglowek_af(api_key)
        if naglowki is None:
            date_cache[date_str] = []
            return []
        try:
            r = requests.get(
                f"{API_BASE}/fixtures",
                headers=naglowki,
                params={"date": date_str},
                timeout=15,
            )
            r.raise_for_status()
            date_cache[date_str] = r.json().get("response", [])
        except (requests.RequestException, ValueError, KeyError) as e:
            log.warning("API-Football date-fetch error (date=%s): %s", date_str, e)
            date_cache[date_str] = []
        req_count += 1
        time.sleep(0.3)
        return date_cache[date_str]

    for row in rows:
        coupon_id = row["id"]
        legs = json.loads(row["legs_json"])
        total_odds = row["total_odds"]
        stake = row["stake_pln"]
        match_date = row["match_date_first"]

        # Sprawdź czy data nie jest za stara
        try:
            leg_date = datetime.fromisoformat(match_date).date()
            if leg_date < cutoff:
                if verbose:
                    print(f"  [SKIP] Kupon #{coupon_id} — data {match_date} za stara (>{days_back}d)")
                continue
        except (ValueError, TypeError):
            pass

        leg_results: list[int | None] = []

        for leg in legs:
            home = leg.get("home", leg.get("mecz", "").split(" vs ")[0])
            away = leg.get("away", leg.get("mecz", "").split(" vs ")[-1])
            tip = leg.get("tip", "")

            fixtures = []
            if req_count < 75:
                fixtures = _get_fixtures_for_date(match_date[:10])

            pending_mock = {"team_home": home, "team_away": away}
            wynik = _znajdz_wynik(pending_mock, fixtures)

            # FALLBACK: Scraper dla kuponu (krytyczne!)
            if not wynik:
                try:
                    from footstats.scrapers.flashscore_results import get_match_result
                    if verbose:
                        reason = "Limit API" if req_count >= 75 else "Brak w API"
                        print(f"  [COUPON SCRAPER FALLBACK] {home} vs {away} ({reason})...")
                    wynik = get_match_result(home, away, match_date[:10])
                except (OSError, ValueError, AttributeError) as e:
                    log.debug("Coupon fallback scraper error: %s", e)

            if wynik:
                correct = oblicz_tip_correct(tip, wynik)
                leg_results.append(correct)
                if verbose:
                    symbol = "✓" if correct == 1 else ("✗" if correct == 0 else "?")
                    print(f"  [{symbol}] {home} vs {away} → {wynik} (typ: {tip})")
            else:
                leg_results.append(None)
                if verbose:
                    print(f"  [NOT FOUND] {home} vs {away} ({match_date[:10]})")

        # Oceń kupon
        if None in leg_results:
            stats["partial"] += 1
            if verbose:
                print(f"  [PARTIAL] Kupon #{coupon_id} — czekam na brakujące wyniki")
            continue

        all_correct = all(r == 1 for r in leg_results)
        new_status = "WIN" if all_correct else "LOSE"
        payout = round(stake * total_odds, 2) if all_correct else 0.0
        roi = round((payout - stake) / stake * 100, 1) if stake else 0.0

        if verbose:
            tag = "DRY" if dry_run else "CLOSE"
            print(f"  [{tag}] Kupon #{coupon_id} → {new_status} | wypłata: {payout} PLN | ROI: {roi}%")

        if not dry_run:
            try:
                with _connect() as conn:
                    conn.execute(
                        "UPDATE coupons SET status=?, payout_pln=?, roi_pct=?, "
                        "settled_at=COALESCE(settled_at, CURRENT_TIMESTAMP) WHERE id=?",
                        (new_status, payout, roi, coupon_id),
                    )
                    # Aktualizuj bankroll przy wygranej
                    if all_correct and payout > 0:
                        cur_balance = conn.execute(
                            "SELECT balance FROM bankroll_state ORDER BY id DESC LIMIT 1"
                        ).fetchone()
                        if cur_balance:
                            new_balance = round(cur_balance["balance"] + payout, 2)
                            conn.execute(
                                "UPDATE bankroll_state SET balance=?, updated_at=? WHERE id=(SELECT MAX(id) FROM bankroll_state)",
                                (new_balance, datetime.now().isoformat()),
                            )
                            conn.execute(
                                "INSERT INTO bankroll_history (timestamp, change_pln, new_balance, type, description) VALUES (?,?,?,?,?)",
                                (datetime.now().isoformat(), payout, new_balance, "WIN", f"Kupon #{coupon_id} WIN"),
                            )
                stats["closed"] += 1
            except (OSError, ValueError, RuntimeError) as e:
                log.error("Błąd zamykania kuponu ID=%s: %s", coupon_id, e)
                stats["errors"] += 1

    if verbose:
        print(f"\n[CouponUpdater] Zamknięte: {stats['closed']} | Częściowe: {stats['partial']} | Błędy: {stats['errors']}")
    return stats


if __name__ == "__main__":
    import argparse
    logging.basicConfig(level=logging.WARNING)

    parser = argparse.ArgumentParser(description="FootStats Results Updater")
    parser.add_argument("--dry",  action="store_true", help="Tylko pokaż co by zaktualizował")
    parser.add_argument("--dni",  type=int, default=2,  help="Ile dni wstecz sprawdzać (domyślnie 2)")
    args = parser.parse_args()

    update_pending(days_back=args.dni, dry_run=args.dry, verbose=True)
    print()
    update_active_coupons(days_back=args.dni, dry_run=args.dry, verbose=True)
