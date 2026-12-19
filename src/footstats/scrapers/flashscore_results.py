"""
flashscore_results.py – Fallback scraper wyników ze FlashScore dla starych meczów.
Ulepszona wersja: korzysta z Flashscore.mobi (lekka wersja HTML) i lepszej normalizacji nazw.
"""

import re
import logging
import requests
from datetime import datetime, timedelta
from pathlib import Path
from footstats.utils.paths import katalog_cache
try:
    from bs4 import BeautifulSoup
    _BS4_OK = True
except ImportError:
    BeautifulSoup = None  # type: ignore[assignment, misc]
    _BS4_OK = False
from footstats.utils.normalize import (
    PROG_DOPASOWANIA_MECZU,
    normalize_team_name,
    team_similarity,
)

log = logging.getLogger(__name__)

# Konfiguracja
FLASHSCORE_MOBI_URL = "https://www.flashscore.mobi"
# UWAGA: `parent.parent.parent` z `scrapers/` to `src/`, wiec domyslnie ten
# cache siedzi w `src/cache/flashscore`, a nie w `cache/` repo jak reszta.
# Nie przenosze tego przy okazji izolacji testow — zmiana kotwicy przesuwa
# produkcyjny cache i jest osobna decyzja.
CACHE_DIR = katalog_cache(
    "flashscore",
    domyslny=Path(__file__).parent.parent.parent / "cache" / "flashscore",
)

_similar = team_similarity

def get_match_result(
    home_team: str,
    away_team: str,
    match_date: str,
    cache_enabled: bool = True,
) -> str | None:
    """
    Pobiera wynik meczu ze FlashScore (mobi).
    """
    # Sama data: znacznik ze strefa ("...Z") dawal datetime ze strefa, a odjecie
    # od naiwnego `today` rzucalo TypeError (G-scrapers-3-3).
    match_date = str(match_date)[:10]
    try:
        date_obj = datetime.fromisoformat(match_date)
    except ValueError:
        log.warning("Niepoprawny format daty: %s", match_date)
        return None

    # Cache check
    if cache_enabled:
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            log.warning("Cache Flashscore niedostepny (%s) — pobieram bez cache", e)
            cache_enabled = False
    if cache_enabled:
        cache_file = CACHE_DIR / f"{match_date}.json"
        if cache_file.exists():
            try:
                import json
                with open(cache_file, "r", encoding="utf-8") as f:
                    cache = json.load(f)
                    key = f"{normalize_team_name(home_team)}_{normalize_team_name(away_team)}"
                    if key in cache:
                        log.debug("Cache hit: %s", key)
                        return cache[key]
            except (OSError, ValueError) as e:
                log.debug("Błąd odczytu cache Flashscore: %s", e)

    # Oblicz offset dla Flashscore.mobi (?d=X)
    # d=0 (dzisiaj), d=-1 (wczoraj) itp.
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    diff = (date_obj - today).days

    # Flashscore.mobi obsługuje zwykle około 7 dni wstecz/przód
    if abs(diff) > 7:
        log.info("Data %s jest poza zasięgiem Flashscore.mobi (offset %d).", match_date, diff)
        return None

    headers = {
        "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 13_5 like Mac OS X) AppleWebKit/605.1.15"
    }
    # Próbuj diff, diff+1, diff-1 — FlashScore czasem datuje mecze późnonocne na następny dzień
    for offset in [diff, diff + 1, diff - 1]:
        if abs(offset) > 7:
            continue
        url = f"{FLASHSCORE_MOBI_URL}/?d={offset}&s=1"
        log.debug("[FlashScore] Próba offset=%d: %s", offset, url)
        try:
            r = requests.get(url, headers=headers, timeout=10)
            r.raise_for_status()
            result = _parse_mobi_html(r.text, home_team, away_team)
            if not result:
                continue
            log.info("[FlashScore] Znaleziono %s vs %s = %s (offset=%d)", home_team, away_team, result, offset)
            if cache_enabled:
                try:
                    import json
                    cache_file = CACHE_DIR / f"{match_date}.json"
                    data = {}
                    if cache_file.exists():
                        with open(cache_file, "r", encoding="utf-8") as f:
                            data = json.load(f)
                    key = f"{normalize_team_name(home_team)}_{normalize_team_name(away_team)}"
                    data[key] = result
                    with open(cache_file, "w", encoding="utf-8") as f:
                        json.dump(data, f, indent=2)
                except (KeyError, ValueError, AttributeError) as e:
                    log.warning("Błąd zapisu cache: %s", e)
            return result
        except (requests.RequestException, RuntimeError, OSError) as e:
            log.debug("FlashScore offset=%d błąd: %s", offset, e)

    log.debug("[FlashScore] Brak wyniku %s vs %s dla %s", home_team, away_team, match_date)
    return None

def _czy_zakonczony(a_attrs: str) -> bool:
    """Czy atrybuty linku wyniku mają klasę CSS `fin` (zakończony mecz mobi).

    Sprawdzamy tokeny atrybutu `class`, nie podciąg całych atrybutów — inaczej
    "finland", "infinite" czy `href="/match/fin/"` byłyby uznane za zakończone.
    """
    m = re.search(r"""class\s*=\s*(?:"([^"]*)"|'([^']*)')""", a_attrs)
    if m is None:
        return False
    return "fin" in (m.group(1) or m.group(2) or "").split()


def _parse_mobi_html(html: str, home: str, away: str) -> str | None:
    """
    Parsuje HTML z wersji mobi w poszukiwaniu meczu.
    Struktura: <span>19:00</span>Home - Away <a ...>2:1</a><br />
    """
    # Używamy regex na liniach dla szybkości i prostoty.
    # Nazw NIE normalizujemy tutaj — robi to `team_similarity` niżej, razem
    # z regułami tożsamości klubu (człony United/City, aliasy, skróty).

    # Szukamy wzorca: TEAM1 - TEAM2 <a ...>SCORE</a>
    # Wykorzystujemy fakt, że mobi ma bardzo powtarzalną strukturę
    lines = html.split("<br />")

    best_match = None
    best_score = 0.0

    for line in lines:
        if "match/" not in line:
            continue

        # Wyciągnij tekst przed linkiem (drużyny) i w linku (wynik)
        # Przykład: <span>19:00</span>Vasteras SK - Hacken <a href="..." class="fin">3:3</a>
        m = re.search(r"</span>(.*?)\s*<a\s([^>]*)>(.*?)</a>", line)
        if m:
            a_attrs = m.group(2)
            # TYLKO mecze ZAKOŃCZONE: flashscore.mobi oznacza je class="fin".
            # Live (minuta gry) / zaplanowane mają inną klasę → pomijamy. Bez tego
            # zwracaliśmy LIVE score jako końcowy → kupon rozliczany przedwcześnie
            # (#242: Norway-Senegal 0-0 @15min → BTTS=nie → cała akumulacja LOST błędnie).
            if not _czy_zakonczony(a_attrs):
                continue
            # Usuń tagi HTML (np. <img class="rcard-1"> przy kartkach/czerwonych kartkach)
            teams_raw = re.sub(r"<[^>]+>", "", m.group(1))
            score = m.group(3).strip()

            if " - " in teams_raw:
                t_home_raw, t_away_raw = teams_raw.split(" - ", 1)

                # Porównaj fuzzy — `team_similarity`, NIE surowy SequenceMatcher.
                #
                # Surowy SequenceMatcher dawał dla Manchester United / Manchester City
                # 0.83 przy progu 0.85: bezpiecznie, ale marginesem 0.02 i wyłącznie
                # przypadkiem — nic w tej liczbie nie mówi o tożsamości klubu.
                # `team_similarity` zna człony odróżniające (United/City/Town/...)
                # i daje tam 0.0, więc odrzucenie wynika z reguły, nie ze zbiegu
                # okoliczności. Ten sam back-door naprawiono w `_znajdz_wynik_fdb`
                # (commit 0cc413c10), gdzie próg 0.70 REALNIE przepuszczał kolizję.
                # Para liczona przez `min`, NIE przez średnią. Średnia pozwalała
                # jednemu idealnemu trafieniu przepchnąć złe dopasowanie drugiej
                # strony:
                #
                #   "Standard - Cercle Brugge" vs mecz "Standard - Club Brugge"
                #   1.00 + 0.75 = średnia 0.88 > 0.85  ->  ROZLICZAŁO
                #
                # Cercle i Club Brugge to dwa różne kluby z Brugii, oba w BEL
                # First Division A. Wymiana SequenceMatcher na `team_similarity`
                # tego NIE załatwiła — uśrednianie było osobną drogą do błędu.
                #
                # Próg zszedł z 0.85 na `PROG_DOPASOWANIA_MECZU` (0.80), bo `min`
                # przy 0.85 odciąłby dopasowania POPRAWNE: "Mechelen" ↔ "KV
                # Mechelen" to dokładnie 0.80 (reguła token-prefix). Przy 0.80
                # przyjmujemy tylko dopasowania wynikające z reguły (dokładne /
                # alias / skrót / inicjały), nie z przypadkowego podobieństwa liter.
                s_h = team_similarity(t_home_raw, home)
                s_a = team_similarity(t_away_raw, away)
                total_score = min(s_h, s_a)

                if total_score >= PROG_DOPASOWANIA_MECZU:
                    print(f"  [FlashScore] Potencjalne dopasowanie: {t_home_raw} - {t_away_raw} ({score}) | sim={total_score:.2f}")

                if total_score >= PROG_DOPASOWANIA_MECZU and total_score > best_score:
                    # FlashScore zwraca "1-0" (myślnik) lub "1:0" (dwukropek)
                    norm_score = score.replace(":", "-").strip()
                    if norm_score not in ("-:-", "--") and re.match(r"^\d+-\d+$", norm_score):
                        best_match = norm_score
                        best_score = total_score

    if best_match:
        log.info("Znaleziono wynik na FlashScore: %s vs %s -> %s (score=%.2f)", home, away, best_match, best_score)
        return best_match

    return None

if __name__ == "__main__":
    # Test lokalny
    logging.basicConfig(level=logging.INFO)

    # Przykład z zgłoszenia: BK Häcken vs GAIS
    # (Załóżmy że grali wczoraj)
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    res = get_match_result("BK Häcken", "GAIS", yesterday)
    print(f"RESULT: {res}")
