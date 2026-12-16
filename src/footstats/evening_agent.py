"""
FootStats Evening Agent
=======================
Uruchamiany o 23:00 — weryfikuje wyniki kuponów przez API-Football.

Użycie:
    python -m footstats.evening_agent
    python -m footstats.evening_agent --date 2026-04-09
"""

import argparse
import sqlite3
import psycopg2
from datetime import datetime
from pathlib import Path
from statistics import median

# Bukmacher-benchmark do kursu zamkniecia (CLV). Ten sam operator, ktorego kolumny
# closing bierze darmowy fallback `scrapers/closing_odds.py` (football-data.co.uk)
# i wobec ktorego mierzylismy edge 28.08 — dwa zrodla CLV musza mierzyc wobec tego
# samego, inaczej ich wyniki nie sa porownywalne.
ID_PINNACLE = 4

from footstats.utils.normalize import normalize_team_name, team_similarity

import requests
from dotenv import load_dotenv
from rich.console import Console
from rich.table import Table

from footstats.core.coupon_tracker import (
    get_active_coupons,
    get_coupon_legs,
    update_coupon_status,
    init_coupon_tables,
    STATUS_ACTIVE,
)
from footstats.core.backtest import init_db, update_result
from footstats.utils.betting import gole_90min_z_fixture, oblicz_tip_correct
from footstats.core.bankroll import credit_win

import logging
log = logging.getLogger(__name__)

console = Console()

API_BASE = "https://v3.football.api-sports.io"


# ── Helpers ───────────────────────────────────────────────────────────────────

_norm = normalize_team_name
_similar = team_similarity


def _wynik_z_fixture(fixture: dict) -> tuple[str, str, str] | None:
    """
    Parsuje fixture z API-Football.
    Zwraca (home_name, away_name, 'HG-AG') lub None jeśli mecz niezakończony.
    Gdy fixture ma dane półczasu (score.halftime) — dołącza sufiks ';HT:hh-ha'
    wymagany przez rynki half-time (np. "[wynik] & gol w każdej połowie").
    """
    status = fixture.get("fixture", {}).get("status", {}).get("short", "")
    if status not in ("FT", "AET", "PEN"):
        return None
    teams = fixture.get("teams", {})
    home = teams.get("home", {}).get("name", "")
    away = teams.get("away", {}).get("name", "")
    # AET/PEN: `goals` to wynik po dogrywce — rozliczamy 90 minutami (score.fulltime).
    gole = gole_90min_z_fixture(fixture)
    if gole is None:
        return None
    hg, ag = gole
    wynik = f"{hg}-{ag}"
    halftime = fixture.get("score", {}).get("halftime", {})
    ht_h, ht_a = halftime.get("home"), halftime.get("away")
    if ht_h is not None and ht_a is not None:
        wynik += f";HT:{ht_h}-{ht_a}"
    return home, away, wynik


def _dopasowanie(home: str, away: str, fh: str, fa: str) -> float:
    """Podobienstwo pary druzyn — SLABSZA ze stron, nie srednia.

    Srednia pozwalala jednemu idealnemu trafieniu przepchnac zle dopasowanie
    drugiej strony:

        kupon "Legia - Lech Poznan"  vs  fixture "Legia - Lechia Gdansk"
        1.00 + 0.58 = srednia 0.79 >= 0.6  ->  PRZECHODZILO

    Lech Poznan i Lechia Gdansk to dwa rozne kluby Ekstraklasy, oba grajace
    z Legia, wiec kupon rozliczal sie wynikiem cudzego meczu. To samo lapalo
    "Rapid - Altach" na fixture "Rapid - Austria Wien" (0.67).

    `min` wymaga, zeby OBIE strony przeszly prog — tak samo jak w daily_phases,
    api_football, daily_agent i sofascore_odds. Prog zostaje `_PROG_PARY`,
    zmienia sie tylko to, ze nie da sie go obejsc jedna dobra polowa.
    """
    return min(_similar(home, fh), _similar(away, fa))


# Prog dopasowania pary druzyn do fixture'a. Zostaje na historycznej wartosci
# 0.6, zeby nie ruszac kalibracji — poprawka dotyczy SPOSOBU liczenia, nie progu.
_PROG_PARY = 0.6


def _find_result(home: str, away: str, fixtures: list[dict]) -> str | None:
    """
    Fuzzy-match drużyn w liście fixtures API-Football.
    Zwraca wynik '2-1' lub None gdy brak dopasowania (obie strony >= _PROG_PARY).
    """
    best_score = 0.0
    best_result: str | None = None
    for fix in fixtures:
        parsed = _wynik_z_fixture(fix)
        if not parsed:
            continue
        fh, fa, wynik = parsed
        score = _dopasowanie(home, away, fh, fa)
        if score > best_score and score >= _PROG_PARY:
            best_score = score
            best_result = wynik
    return best_result


def _jest_manual(kupon) -> bool:
    """Czy kupon pochodzi z dziennika ręcznego (row-safe: dict i sqlite3.Row)."""
    klucze = kupon.keys()
    return any(
        k in klucze and kupon[k] == "manual" for k in ("kupon_type", "phase")
    )


def _save_coupon_legs(coupon_id: int, updated_legs: list[dict]) -> None:
    """Zapisuje zaktualizowane legs_json (z result/leg_won per leg) do DB."""
    import json
    from footstats.core.backtest import _connect as _db_connect
    try:
        with _db_connect() as conn:
            conn.execute(
                "UPDATE coupons SET legs_json=? WHERE id=?",
                (json.dumps(updated_legs, ensure_ascii=False), coupon_id),
            )
    except (OSError, ValueError) as e:
        log.warning("Błąd zapisu legs_json dla kuponu #%s: %s", coupon_id, e)


def _status_kuponu(nogi_statusy: list[str]) -> str:
    """
    Oblicza finalny status kuponu z listy statusów nóg.
    Wejście: lista 'WIN' | 'LOSS' | 'PENDING' | 'VOID'
    Przegrana noga przesądza akumulator mimo nierozegranych pozostałych
    (ta sama reguła co `any_leg_lost` w `settle_active_coupons`).
    """
    if not nogi_statusy:
        return "VOID"
    if "LOSS" in nogi_statusy:
        return "LOST"
    if "PENDING" in nogi_statusy:
        return STATUS_ACTIVE  # "ACTIVE" — czekamy na resztę meczów
    if all(s == "WIN" for s in nogi_statusy):
        return "WON"
    if all(s == "VOID" for s in nogi_statusy):
        return "VOID"
    return "PARTIAL"


# ── API ───────────────────────────────────────────────────────────────────────

def _fetch_results_today(api_key: str, date_str: str, retries: int = 3) -> list[dict]:
    """Pobiera zakończone mecze z API-Football dla daty YYYY-MM-DD (retry x3)."""
    import time

    from footstats.scrapers.results_updater import AF_HORYZONT_DNI, data_w_zasiegu_af

    # Darmowy plan odpowiada tylko na okno `dzis +/-1 dzien`; poza nim odmowa wraca
    # jako HTTP 200 z bledem w tresci, wiec retry nic nie zmieni — a request jest
    # juz wydany. Nie pytamy.
    if not data_w_zasiegu_af(date_str):
        console.print(f"[dim]Data {date_str} poza zasiegiem API-Football "
                      f"(prog {AF_HORYZONT_DNI} dni) — pomijam zapytanie.[/dim]")
        return []

    from footstats.scrapers.results_updater import _naglowek_af
    naglowki = _naglowek_af(api_key)
    if naglowki is None:
        return []

    for attempt in range(1, retries + 1):
        try:
            r = requests.get(
                f"{API_BASE}/fixtures",
                headers=naglowki,
                params={"date": date_str, "status": "FT"},
                timeout=15,
            )
            if r.status_code == 200:
                return r.json().get("response", [])
            console.print(f"[yellow]API-Football HTTP {r.status_code} (próba {attempt}/{retries})[/yellow]")
        except (requests.RequestException, ValueError, KeyError) as e:
            console.print(f"[yellow]API-Football błąd sieci (próba {attempt}/{retries}): {e}[/yellow]")
        if attempt < retries:
            time.sleep(10 * attempt)
    return []


# ── CLV ───────────────────────────────────────────────────────────────────────

def _find_fixture_id(home: str, away: str, fixtures: list[dict]) -> int | None:
    """Zwraca API-Football fixture.id dla pary drużyn, lub None."""
    for fix in fixtures:
        parsed = _wynik_z_fixture(fix)
        if not parsed:
            continue
        fh, fa, _ = parsed
        if _dopasowanie(home, away, fh, fa) >= _PROG_PARY:
            return fix.get("fixture", {}).get("id")
    return None


def _fetch_closing_odds(api_key: str, fixture_id: int) -> float | None:
    """
    Pobiera kurs zamknięcia 1X2 'Home Win' z API-Football /odds — z PINNACLE.

    Do 2026-09-03 brało `bookmakers[0]`, czyli kogokolwiek dostawca zwrócił
    pierwszego (docstring twierdził „Bet365 id=1" — nieprawda w obu członach:
    kod nikogo nie szukał, a Bet365 ma id 8).

    ZMIERZONE na Aston Villa vs Arsenal (31.08), strona gospodarza, 12 bukmacherów:

        William Hill 5.80 ... Pinnacle 6.34 ... Betfair 6.50

    Rozrzut 12% na tym samym zdarzeniu, a pierwszy na liście był NAJNIŻSZY.
    To nie szum, tylko obciążenie: CLV porównuje kurs wzięty z kursem zamknięcia,
    więc systematycznie gorszy benchmark zawyża naszą przewagę — a kolejność
    zależy od dostawcy, nie od nas.

    Pinnacle, bo to ten sam operator, którego kolumny closing bierze darmowy
    fallback `closing_odds.py`. Dwa źródła CLV muszą mierzyć wobec tego samego,
    inaczej ich wyniki nie są porównywalne.

    Bez Pinnacle: MEDIANA stawki. Odporna na skrajności i deterministyczna —
    „pierwszy z listy" nie był ani jednym, ani drugim.
    """
    from footstats.scrapers.results_updater import _naglowek_af
    naglowki = _naglowek_af(api_key)
    if naglowki is None:
        # Kurs zamknięcia i tak ma darmowy fallback (football-data.co.uk, kolumny
        # closing Pinnacle) — patrz wołający. Zamknięta bramka nie gubi CLV.
        return None
    try:
        r = requests.get(
            f"{API_BASE}/odds",
            headers=naglowki,
            params={"fixture": fixture_id, "bet": 1},  # bet=1 → Match Winner
            timeout=10,
        )
        if r.status_code != 200:
            return None
        resp = r.json().get("response", [])
        if not resp:
            return None
        bookmakers = resp[0].get("bookmakers", [])
        if not bookmakers:
            return None

        def _kurs_gospodarza(bookmaker: dict) -> float | None:
            """Kurs strony gospodarza z pierwszego rynku bukmachera, albo None."""
            for bet in bookmaker.get("bets", []):
                for v in bet.get("values", []):
                    # values: [{"value": "Home", "odd": "1.85"}, {"value": "Draw", ...}]
                    if str(v.get("value", "")).lower() in ("home", "1"):
                        try:
                            return float(v["odd"])
                        except (TypeError, ValueError) as e:
                            # Cisza tutaj znaczylaby "ten bukmacher nie podal kursu",
                            # a znaczy "podal cos, czego nie umiemy odczytac". Przy
                            # Pinnacle wywraca to CALY benchmark CLV na mediane,
                            # nie zmieniajac niczego widocznego.
                            console.print(
                                f"[yellow]Kurs {v.get('odd')!r} od bukmachera "
                                f"{bookmaker.get('name')} nieparsowalny ({e}) — "
                                f"pomijam go w benchmarku CLV[/yellow]"
                            )
                            return None
            return None

        kursy = {b.get("id"): _kurs_gospodarza(b) for b in bookmakers}
        kursy = {bid: k for bid, k in kursy.items() if k}

        if not kursy:
            return None
        if ID_PINNACLE in kursy:
            return kursy[ID_PINNACLE]
        return median(sorted(kursy.values()))
    except (ValueError, KeyError, requests.RequestException):
        pass
    return None


# ── Telegram ──────────────────────────────────────────────────────────────────

def _kurs_zamkniecia_nogi(
    typ: str, home: str, away: str, data: str,
    api_key: str, fixtures: list[dict] | None,
) -> float | None:
    """Kurs zamknięcia ZDARZENIA, na które postawiła ta noga. None gdy brak.

    Kolejność źródeł jest odwrotna niż do 2026-09-07, i to celowo. Darmowe CSV
    football-data notuje 1X2 **i** Over/Under 2.5, więc pokrywa wszystkie typy,
    które da się porównać; `_fetch_closing_odds` pyta API-Football o `bet=1`
    (Match Winner) i oddaje wyłącznie stronę gospodarza. Wołanie go dla `2` albo
    `Over 2.5` powtarzałoby dokładnie ten błąd, który ta zmiana usuwa — tyle że
    w drugim źródle. Oba mierzą wobec Pinnacle, więc wyniki zostają porównywalne.

    Typ bez odpowiednika w CSV (BTTS, podwójna szansa, inna linia, kombinacja
    BetBuildera — 24% rozliczonych nóg) zostaje BEZ CLV. Podstawienie „bliskiej"
    ceny dałoby przewagę wziętą z różnicy zdarzeń, nie z jakości typu.
    """
    from footstats.scrapers import closing_odds as _co

    try:
        kursy = _co.kursy_zamkniecia(home, away, data)
        kurs = _co.kurs_dla_typu(kursy, typ)
    except (OSError, ValueError, KeyError, TypeError) as e:
        # CLV to telemetria — rozliczenie kuponu jest ważniejsze i musi trwać.
        log.warning("CLV dla %s vs %s: zrodlo kursow zamkniecia padlo (%s: %s)",
                    home, away, type(e).__name__, e)
        return None
    if kurs:
        log.debug("CLV %s vs %s [%s] = %.2f (%s)", home, away, typ, kurs,
                  (kursy or {}).get("zrodlo", "football-data"))
        return kurs

    # API-Football tylko dla gospodarza — to jedyny wynik, jaki `bet=1` zwraca.
    if " ".join(str(typ or "").split()).upper() != "1" or not fixtures:
        return None
    fix_id = _find_fixture_id(home, away, fixtures)
    if not fix_id:
        return None
    return _fetch_closing_odds(api_key, fix_id)


# Błędy zapytania do bazy: sqlite3 (testy/legacy) i psycopg2 (prod).
_BLEDY_BAZY: tuple[type[BaseException], ...] = (
    OSError, ValueError, RuntimeError, KeyError, sqlite3.Error, psycopg2.Error)


def _statystyki_raportu() -> dict[str, int]:
    """Liczby do raportu — z BAZY, nie z liczników pętli.

    Pętla evening nie rozlicza już nic bez fixtures API-Football (kupony
    rozlicza `/cron/settle`), więc jej liczniki są puste z konstrukcji.
    Rozliczone w 24 h = `settled_at`; zaległe = aktywne, których ostatni mecz
    (data nogi albo `match_date_first`) był przed dzisiejszą datą, czyli
    ponad ~24 h temu przy przebiegu o 23:00.
    """
    import json
    from datetime import date, timedelta, timezone
    from footstats.core.coupon_settlement import _data_poprawna, _najpozniejsza_data
    from footstats.core.coupon_tracker import ACTIVE_STATUSES, _exec

    # CURRENT_TIMESTAMP w bazie jest w UTC — próg liczymy tak samo.
    prog = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")

    def _fn(conn):
        rozl = conn.execute(
            "SELECT status, COUNT(*) AS n FROM coupons"
            " WHERE settled_at >= ? GROUP BY status", (prog,),
        ).fetchall()
        aktywne = conn.execute(
            "SELECT legs_json, match_date_first FROM coupons WHERE status IN (?, ?)",
            tuple(ACTIVE_STATUSES),
        ).fetchall()
        return rozl, aktywne

    rozl, aktywne = _exec(_fn)
    wg_statusu = {r["status"]: int(r["n"]) for r in rozl}
    dzis = date.today()
    zalegle = 0
    for row in aktywne:
        try:
            legs = json.loads(row["legs_json"] or "[]")
        except ValueError:
            log.warning("Raport evening: nieczytelne legs_json aktywnego kuponu")
            legs = []
        ostatni = _data_poprawna(_najpozniejsza_data(legs, row["match_date_first"] or ""))
        if ostatni is not None and ostatni < dzis:
            zalegle += 1
    return {
        "won": wg_statusu.get("WON", 0),
        "lost": wg_statusu.get("LOST", 0),
        "void": wg_statusu.get("VOID", 0) + wg_statusu.get("PARTIAL", 0),
        "aktywne": len(aktywne),
        "zalegle": zalegle,
    }


def _wiersze_raportu(summary: dict) -> list[str]:
    """Wiersze raportu (Telegram i konsola) z bazy; przy błędzie „brak danych”."""
    try:
        st = _statystyki_raportu()
        wiersze = [
            f"Rozliczone w 24 h: W {st['won']} / L {st['lost']} / V {st['void']}",
            f"Aktywne: {st['aktywne']}, w tym zaległe {st['zalegle']}"
            " (ostatni mecz ponad 24 h temu)",
        ]
    except _BLEDY_BAZY as e:  # raport nie może wywrócić joba
        log.warning("Raport evening: brak danych z bazy: %s: %s", type(e).__name__, e)
        wiersze = ["Rozliczone w 24 h: brak danych", "Aktywne: brak danych"]
    if "clv_nowe" in summary:
        wiersze.append(f"CLV: {summary.get('clv_nowe', 0)} nowych,"
                       f" zaległe {summary.get('clv_zalegle', 0)}")
    return wiersze


def _send_telegram_summary(summary: dict, date_str: str) -> None:
    try:
        from footstats.utils.telegram_notify import send_message
        send_message("\n".join([f"* Evening Report {date_str}*", *_wiersze_raportu(summary)]))
    except (ImportError, OSError, RuntimeError):
        pass  # Telegram opcjonalny


# ── Główna funkcja ────────────────────────────────────────────────────────────

def run_evening_agent(date_str: str | None = None) -> dict:
    """
    Weryfikuje wyniki kuponów dla danej daty.
    Zwraca dict: {checked, won, lost, partial, active}.
    Uruchamiany o 23:00 przez Task Scheduler — automatyczne rozliczanie kuponu.
    """
    load_dotenv()
    # Klucz przez bramkę (`core.apisports_gate`) — domyślnie ZAMKNIĘTĄ, bo konto
    # api-sports jest zawieszone (2026-09-02).
    #
    # Wcześniej brak klucza ZATRZYMYWAŁ cały wieczorny przebieg. To było zbyt
    # ostre: API-Football jest tu jednym ze źródeł wyników, a nie warunkiem
    # działania — kupony rozlicza `settle_active_coupons` (pięć źródeł), kurs
    # zamknięcia ma fallback na football-data.co.uk, a auto-refit kalibracji
    # nie dotyka tego API w ogóle. Zatrzymanie na starcie kasowało te trzy
    # rzeczy razem z tą jedną, której brakowało.
    from footstats.core.apisports_gate import klucz as _klucz_af

    api_key = _klucz_af() or ""
    if not api_key:
        console.print("[yellow]API-Football niedostępny (bramka zamknięta lub brak "
                      "klucza) — jadę bez niego: rozliczenie z pozostałych źródeł, "
                      "kurs zamknięcia z football-data.co.uk[/yellow]")

    date_str = date_str or datetime.now().strftime("%Y-%m-%d")
    from datetime import datetime as dt
    now = dt.now().strftime("%Y-%m-%d %H:%M:%S")
    console.rule(f"[bold cyan]Evening Agent START — {date_str} ({now})[/bold cyan]")
    console.print("[dim]Proces: Automatyczne rozliczanie kuponów (scheduled @ 23:00)[/dim]")

    init_coupon_tables()
    init_db()

    # `init_db` robi tylko CREATE TABLE IF NOT EXISTS — na ISTNIEJĄCEJ bazie nie
    # doda kolumny z nowej migracji. Dotąd migracje odpalało wyłącznie `api/main.py`,
    # przez co poprawność zależała od kolejności wdrożenia (API przed jobami).
    # Idempotentne, więc powtórzenie nic nie kosztuje.
    try:
        from footstats.db.migrations import run_migrations
        run_migrations()
    except (OSError, ValueError, RuntimeError, ImportError, psycopg2.Error) as e:
        log.error("Migracje pominięte przy starcie evening: %s", e)

    # Rozlicz WSZYSTKIE pending predykcje (nie tylko nogi kuponów) — standalone typy
    # Groq + System paper-trading. Bez tego predictions.tip_correct nie rośnie i
    # calibration_monitor / walidacja są zagłodzone (fix 06-18).
    try:
        from footstats.scrapers.results_updater import update_pending
        rp = update_pending(days_back=3, dry_run=False, verbose=False)
        console.print(f"[dim]Predykcje pending: rozliczono {rp.get('updated', 0)}[/dim]")
    except (OSError, ValueError, RuntimeError, ImportError) as e:
        console.print(f"[yellow]update_pending pominięty: {e}[/yellow]")

    # D2 (06-20): auto-refit kalibracji co +30 settled predykcji (gate i tak pod kontrolą usera).
    try:
        from footstats.core.probability_calibrator import maybe_refit_calibration
        if maybe_refit_calibration():
            console.print("[dim]Kalibracja: auto-refit wykonany (calibration.json zaktualizowany)[/dim]")
    except (OSError, ValueError, RuntimeError, ImportError) as e:
        console.print(f"[yellow]auto-refit kalibracji pominięty: {e}[/yellow]")

    fixtures = _fetch_results_today(api_key, date_str)
    console.print(f"[dim]API-Football: {len(fixtures)} zakończonych meczów[/dim]")

    # WSZYSCY userzy (System 408 + admin 2 + realni). Wcześniej default user_id=1 → 0 kuponów
    # (nikt nie ma user_id=1) → evening rozliczał 0. Stale DRAFT VOIDuje settle_active_coupons (daily_agent).
    active_coupons = get_active_coupons(user_id=None)
    console.print(f"[dim]Aktywne kupony do weryfikacji: {len(active_coupons)}[/dim]")

    summary: dict = {"checked": 0, "won": 0, "lost": 0, "partial": 0, "active": 0}
    nowe_wyniki = 0
    # Licznik, nie flaga: CLV jest telemetrią, więc nie przerywa przebiegu, gdy
    # źródło milczy — a bez tej liczby zero wygląda identycznie jak brak meczów.
    # Dokładnie tak przeżył bug `if pred_id:`: joby kończyły exit=0 przez całą
    # historię projektu, a `clv_closing_odds` było NULL w 295 na 295 wierszy.
    nowe_clv = 0
    nog_rozliczonych = 0

    if not fixtures:
        # Źródło wyników milczy (API-Football wyłączony) — kupony rozlicza
        # `/cron/settle`. Pętla bez wyników mogłaby tylko kasować `result/leg_won`
        # nóg rozliczonych wcześniej, więc nie dotykamy tabeli `coupons` wcale.
        log.info("Evening: brak fixtures — rozliczanie kuponów robi /cron/settle,"
                 " pomijam pętlę po %d aktywnych", len(active_coupons))
        active_coupons = []

    for kupon in active_coupons:
        # Kupony dziennika rozlicza `settle_manual_coupons` (netto, bez bankrollu);
        # brutto z `credit_win` byłoby inną regułą dla tych samych pieniędzy.
        if _jest_manual(kupon):
            continue
        legs = get_coupon_legs(kupon["id"])
        nogi_statusy: list[str] = []
        updated_legs = [dict(leg) for leg in legs]  # kopia z per-leg results
        zmieniona = False

        for leg_idx, leg in enumerate(legs):
            # Noga rozliczona wcześniej (inny dzień / `/cron/settle`) zostaje
            # w całości — dzisiejsze fixtures jej nie obejmują.
            if leg.get("leg_won") is not None:
                nogi_statusy.append("WIN" if leg["leg_won"] else "LOSS")
                continue

            home   = leg.get("gospodarz") or leg.get("home", "")
            away   = leg.get("goscie")    or leg.get("away", "")
            ai_tip = leg.get("tip") or leg.get("typ") or leg.get("ai_tip", "")

            wynik = _find_result(home, away, fixtures)
            if wynik is None:
                nogi_statusy.append("PENDING")
                continue

            correct = oblicz_tip_correct(ai_tip, wynik)
            if correct is None:
                # Typ nie do oceny z samego wyniku — nie VOID (zablokowałby kupon
                # jako PARTIAL/VOID), tylko czekamy dalej.
                nogi_statusy.append("PENDING")
                continue
            nogi_statusy.append("WIN" if correct == 1 else "LOSS")
            nog_rozliczonych += 1

            # Zapisz per-leg wynik
            updated_legs[leg_idx]["result"] = wynik
            updated_legs[leg_idx]["leg_won"] = correct == 1
            zmieniona = True
            nowe_wyniki += 1

            # CLV liczy się dla KAŻDEJ nogi, nie tylko tej z `prediction_id`.
            # Do 2026-09-07 cały ten blok stał pod `if pred_id:`, a tego klucza
            # nikt nigdy nie zapisywał (0 na 82 nogi w 60 rozliczonych kuponach)
            # — stąd `clv_closing_odds IS NULL` dla wszystkich 295 predykcji.
            # Samo dopisanie klucza by nie wystarczyło: `system_paper` tworzy
            # 429 z 439 rozliczonych kuponów i w ogóle nie dotyka `predictions`.
            closing = _kurs_zamkniecia_nogi(
                ai_tip, home, away, str(leg.get("data") or date_str), api_key, fixtures)
            if closing:
                updated_legs[leg_idx]["clv_closing"] = closing
                nowe_clv += 1

            pred_id = leg.get("prediction_id")
            if pred_id:
                try:
                    update_result(pred_id, wynik)
                except (ValueError, KeyError) as e:
                    console.print(f"[yellow]Warning: Could not update prediction {pred_id}: {e}[/yellow]")

                if closing:
                    try:
                        from footstats.core.clv_tracker import record_closing_odds
                        record_closing_odds(pred_id, closing)
                    except (ImportError, ValueError, KeyError, OSError) as e:
                        log.debug("CLV dla predykcji %s nieustalone: %s", pred_id, e)
                    except psycopg2.Error as e:
                        # CLV to pomiar — awaria zapisu nie może zatrzymać rozliczania kuponów.
                        log.warning("CLV dla predykcji %s niezapisane: %s", pred_id, e)

        # Zapisz per-leg wyniki do DB — tylko gdy cokolwiek się zmieniło
        if zmieniona:
            _save_coupon_legs(kupon["id"], updated_legs)

        nowy_status = _status_kuponu(nogi_statusy)

        if nowy_status != STATUS_ACTIVE:
            payout = None
            if nowy_status == "WON":
                stake = kupon["stake_pln"] or 10.0
                odds  = kupon["total_odds"] or 1.0
                payout = round(stake * odds, 2)  # brutto, przed podatkiem

            # CAS (D3): NAJPIERW status (tylko z odczytanego stanu), POTEM kredyt.
            # Kolejność zamyka: (a) wyścig z settle_active_coupons (drugi proces nie
            # przejdzie CAS → zero podwójnego kredytu), (b) re-kredyt po crashu
            # (retry nie zobaczy już ACTIVE/DRAFT). Pętla rozlicza DRAFT i ACTIVE,
            # więc guard = status z odczytu, nie sztywne ACTIVE.
            stary_status = kupon["status"] if "status" in kupon.keys() else STATUS_ACTIVE
            zmienione = update_coupon_status(
                kupon["id"], nowy_status, payout_pln=payout,
                expected_status=stary_status,
            )
            if not zmienione:
                console.print(
                    f"[yellow]Kupon ID={kupon['id']} rozliczony równolegle — pomijam kredyt[/yellow]"
                )
            elif nowy_status == "WON" and payout:
                # kupon bywa sqlite3.Row (brak .get) albo dict — row-safe odczyt.
                uid = kupon["user_id"] if "user_id" in kupon.keys() else None
                if uid is not None:
                    # Pełna wygrana brutto do WŁAŚCICIELA (nie phantom user_id=1,
                    # nie ×0.88) — spójnie z coupon_settlement.
                    credit_win(payout, uid, f"Wygrana kuponu ID={kupon['id']}")
            key = nowy_status.lower()
            summary[key] = summary.get(key, 0) + 1
        else:
            summary["active"] += 1

        summary["checked"] += 1

    summary["clv_nowe"] = nowe_clv
    summary["nogi_rozliczone"] = nog_rozliczonych
    if nog_rozliczonych:
        console.print(f"[dim]CLV: {nowe_clv}/{nog_rozliczonych} rozliczonych nog"
                      f" ma kurs zamkniecia[/dim]")
        if not nowe_clv:
            # Zero przy niezerowej liczbie nog = zrodlo padlo albo wszystkie typy
            # sa niemapowalne. Jedno i drugie znaczy, ze CLV przestalo powstawac,
            # a to jest jedyny pomiar "czy bijemy linie zamkniecia".
            log.warning("CLV: zadna z %d rozliczonych nog nie dostala kursu"
                        " zamkniecia — sprawdz football-data.co.uk i slownik typow",
                        nog_rozliczonych)

    # Nogi z POPRZEDNICH dni. CSV football-data dopisuje mecze z opoznieniem,
    # wiec w dniu meczu Over/Under nie dostawal kursu nigdy (0 z 68 nog od 06.09),
    # a "1" tylko przez fallback API-Football. Szczegoly w `core/clv_zalegle`.
    try:
        from footstats.core.clv_zalegle import uzupelnij_clv_zaleglych
        uzup, spr = uzupelnij_clv_zaleglych(dt.strptime(date_str, "%Y-%m-%d").date())
        summary["clv_zalegle"] = uzup
        console.print(f"[dim]CLV zalegle: {uzup}/{spr} nog z poprzednich dni"
                      f" dostalo kurs zamkniecia[/dim]")
    except (OSError, ValueError, KeyError, RuntimeError, ImportError) as e:
        log.warning("CLV zalegle pominiete: %s: %s", type(e).__name__, e)

    # Wyświetl tabelę
    _print_summary_table(summary)

    # Auto-trainer po 20+ nowych wynikach (tylko przez wspólny wyłącznik AUTO_TRENING)
    _moze_odpal_auto_trener(nowe_wyniki)

    _send_telegram_summary(summary, date_str)

    # Alert jeśli daily agent nie generował predykcji >26h
    try:
        from footstats.utils.telegram_notify import check_and_alert_agent_down
        check_and_alert_agent_down()
    except (ImportError, OSError, RuntimeError):
        pass

    return summary


def _moze_odpal_auto_trener(nowe_wyniki: int) -> bool:
    """Trener po 20+ nowych wynikach — TYLKO przez wspólny wyłącznik AUTO_TRENING."""
    from footstats.core.backtest import auto_trening_wlaczony, odpal_trener_w_tle
    if nowe_wyniki < 20 or not auto_trening_wlaczony():
        return False
    console.print(f"[green]{nowe_wyniki} nowych wyników → uruchamiam auto-trainer...[/green]")
    if not odpal_trener_w_tle(cwd=Path(__file__).parents[2]):
        console.print("[red]Auto-trainer: start nieudany — szczegóły w logu[/red]")
        return False
    return True


def _print_summary_table(summary: dict) -> None:
    t = Table(title="Evening Agent — Podsumowanie")
    t.add_column("Status", style="cyan")
    t.add_column("Liczba", justify="right")
    for wiersz in _wiersze_raportu(summary):
        nazwa, _, wartosc = wiersz.partition(": ")
        t.add_row(nazwa, wartosc)
    console.print(t)


if __name__ == "__main__":
    # Logi JSON tylko przy uruchomieniu jako job — `run_evening_agent` wolaja
    # tez testy, a te nie maja powodu przestawiac globalnej konfiguracji logow.
    from footstats.core.logging_config import skonfiguruj_logi_json
    skonfiguruj_logi_json()

    parser = argparse.ArgumentParser(description="FootStats Evening Agent")
    parser.add_argument("--date", default=None, help="Data YYYY-MM-DD (default: dziś)")
    args = parser.parse_args()
    run_evening_agent(args.date)
