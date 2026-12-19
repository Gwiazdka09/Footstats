from bs4 import BeautifulSoup
import logging

logger = logging.getLogger(__name__)


try:
    from playwright.sync_api import Error as PlaywrightError, sync_playwright
except ImportError:
    PlaywrightError = RuntimeError
    sync_playwright = None

from footstats.scrapers.referee_db import upsert_referee

ZAWODTYPER_URL = "https://zawodtyper.pl/statystyki-sedziow/"

COUNTRY_MAP = {
    "Anglia": "England",
    "Francja": "France",
    "Hiszpania": "Spain",
    "Holandia": "Netherlands",
    "Niemcy": "Germany",
    "Polska": "Poland",
    "Włochy": "Italy",
    "Wochy": "Italy",  # Fallback for encoding issues
}

def fetch_referees_zawodtyper() -> None:
    """Fetch referee stats from zawodtyper.pl using Playwright (sync)."""
    if sync_playwright is None:
        # Bez Playwrighta wcześniej leciał NameError, którego wołający nie łapał.
        logger.warning("[ZawodTyper] playwright niedostępny — pomijam sędziów")
        return
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                logger.info(f"[ZawodTyper] Ładuję stronę: {ZAWODTYPER_URL} ...")
                page.goto(ZAWODTYPER_URL, timeout=30000)
                page.wait_for_timeout(3000)  # Czekamy na Vue.js/React hydration
                content = page.content()
            finally:
                # Zamykamy także po timeoucie — wcześniej przeglądarka zostawała otwarta.
                browser.close()

            soup = BeautifulSoup(content, "html.parser")
            tables = soup.find_all("table")
            logger.info(f"[ZawodTyper] Znaleziono {len(tables)} tabel. Parsowanie danych...")

            ref_count = 0
            for tbl in tables:
                parent = tbl.find_parent("div", class_="overflow-hidden")
                if not parent:
                    continue
                grand_parent = parent.parent
                header = grand_parent.find(["span"])
                country_raw = header.text.strip().split(":")[0] if header else "Unknown"
                country = COUNTRY_MAP.get(country_raw, country_raw)

                trs = tbl.find_all("tr")
                # Pomijamy th (trs[0])
                # Kolumny: L.P | Sędzia | M | F | K | Ż.K. | CZ.K.
                #          0      1      2   3   4    5      6
                for tr in trs[1:]:
                    tds = tr.find_all(["td", "th"])
                    if len(tds) >= 7:
                        name = tds[1].text.strip()
                        matches_str = tds[2].text.strip()
                        yellows_str = tds[5].text.strip()
                        reds_str = tds[6].text.strip()

                        try:
                            m = int(matches_str)
                            y = int(yellows_str)
                            r = int(reds_str)
                            if m > 0:
                                stats = {
                                    "country": country,
                                    "avg_yellow": round(y / m, 2),
                                    "avg_red": round(r / m, 3),
                                    # Zawodtyper nie podaje — None, żeby nie
                                    # nadpisać zerem wartości z innego źródła.
                                    "avg_goals": None,
                                    "home_win_pct": None,
                                    "n_matches": m
                                }
                                upsert_referee(name, stats)
                                ref_count += 1
                        except ValueError:
                            pass

            logger.info(f"[ZawodTyper] Zaktualizowano pomyślnie {ref_count} sędziów z {len(tables)} lig.")

    except (PlaywrightError, ValueError, RuntimeError) as e:
        logger.error(f"[ZawodTyper] Błąd scrape'owania: {e}")

if __name__ == "__main__":
    fetch_referees_zawodtyper()
