# FootStats: kontekst dla Gemini (code review)

Ten plik czyta Gemini CLI / Gemini Code Assist. Jest dla osoby, która dołącza do repo
i chce, żeby Gemini przejrzał kod świeżym okiem. Pełne instrukcje projektu: `CLAUDE.md`,
mapa katalogów: `PROJECT_STRUCTURE.md`, stan i metryki: `STATUS.md`, backlog: `TODO.md`.

## Czym jest projekt

Predykcje meczów piłkarskich (Poisson / Dixon-Coles + ensemble z ceną rynkową) oraz
**dziennik kuponów użytkowników** ze śledzeniem ich trafności. Produktem jest dziennik,
nie typy: nasz model jest zmierzony i **nie bije rynku bukmacherskiego** (n=120 351
meczów, 39 lig na 39 ujemne). Propozycje w stylu „value betting”, „Kelly na naszych
prawdopodobieństwach” albo „nowe cechy podniosą trafność” były już testowane — jeśli
Gemini coś takiego zasugeruje, potrzebny jest pomiar out-of-sample, nie intuicja.

- Backend: Python 3.12, FastAPI, Playwright (scraping), Groq (`openai/gpt-oss-120b`).
  Groq jest wołany w potoku typów (`daily_agent._analizuj_groq` → `ai_analiza_pewniaczki`),
  ale jego wybór nadpisuje model: guardy w `config.py` (sekcja C2) podmieniają tip na argmax modelu.
  To dobre miejsce do przeglądu — czy żadna ścieżka nie przepuszcza surowego tipu LLM.
- Frontend: GUI produkcyjne React + Vite + Tailwind v4 w `src/footstats/gui/` (Vercel).
  Starszy panel Streamlit (`dashboard.py`, extra `dashboard`) i Brain Graph (vis-network) to narzędzia lokalne.
- Prod: Cloud Run (API + Jobs 11:00 i 23:00), baza Supabase Postgres. Lokalnie SQLite do backtestów.
- Język kodu i komentarzy: polski (nazwy funkcji często po polsku).

## Jak uruchomić testy bez sekretów

```bash
pip install -e ".[api,ai,scraper,dev]"
DATABASE_URL="" FOOTBALL_API_KEY=test APISPORTS_KEY=test BZZOIRO_KEY=test GROQ_API_KEY=test \
  python -m pytest tests/ -q
```

Pusty `DATABASE_URL` **wyłącza** produkcyjnego Postgresa (nie ma cichego przełączenia na SQLite):
`utils/db._get_pool()` rzuca wtedy `RuntimeError`, a testy dotykające bazy mają ją podmienioną
w fixture'ach. `tests/conftest.py` przerywa całą sesję, jeśli `DATABASE_URL` wskazuje produkcję.
Plik `.env` nie jest w repo i nie jest potrzebny do testów; wzór zmiennych jest w `.env.example`.

## Na co warto patrzeć (tu szukamy pomocy)

Historia projektu pokazuje powtarzalny wzorzec: **zielone testy przy martwej produkcji**.
Najcenniejsze znaleziska to:

1. **Ciche awarie** — `except` łapiący za dużo, fallback zwracający pustą listę bez logu,
   kod, który nigdy się nie wykonuje na produkcji (flaga, kolejność zapisu, brak pliku w obrazie Dockera).
2. **Jedna reguła w kilku kopiach** — ta sama logika (np. filtr rynków, normalizacja nazw drużyn)
   powielona w kilku miejscach i rozjechana.
3. **Lookahead / przeciek danych** w backtestach i walk-forward (`src/footstats/core/`, `scripts/`).
4. **Rozliczanie kuponów** — `core/coupon_settlement.py`, `utils/betting.py`, dopasowanie nazw drużyn.
5. **Bezpieczeństwo API** — `src/footstats/api/` (JWT, uprawnienia do cudzych kuponów, błędy zdradzające szczegóły).
6. **Testy, które przechodzą z niewłaściwego powodu** — monkeypatch w złym miejscu, atrapy zamiast kodu.

Mniej przydatne: kosmetyka stylu, zmiana nazw na angielskie, przepisywanie działających modułów.

## Współpraca z Claude (Antigravity)

**Role:** Claude (Claude Code) jest głównym programistą — pisze kod, decyduje o implementacji,
robi PR-y. Gemini jest drugą parą oczu: patrzy z innej perspektywy, wyłapuje to, co główny
programista przeoczył, i **przynosi własne pomysły** — nie tylko błędy. Wspólna tablica: `docs/gemini_review.md`.

1. Gemini: `/review-modul <moduł>` → dopisuje znaleziska `G-<moduł>-<nr>` ze statusem `OTWARTE`
   oraz pomysły `P-<moduł>-<nr>` ze statusem `NOWY` (ulepszenia, uproszczenia, inne podejście,
   rzeczy, których brakuje). Pomysł może być śmiały — ale z uzasadnieniem i miejscem w kodzie.
2. Claude: sprawdza każde w kodzie i zmienia status na `POTWIERDZONE`, `ODRZUCONE — <powód z plik:linia>`
   albo `NAPRAWIONE — PR #<nr>`. Pomysły ocenia: `PRZYJĘTY — PR #<nr>`, `ODŁOŻONY — <dlaczego>`
   albo `ODRZUCONY — <dlaczego>`. Poprawki tylko przez gałąź + PR.
   Pomysły dotyczące modelu predykcji podlegają zasadom odmrożenia z `CLAUDE.md` (tylko 1X2,
   podwójna szansa, O/U, BTTS; jedna zmiana na 1–2 tygodnie, pomiar przed wdrożeniem).
3. Gemini: `/sprawdz-claude <twierdzenie | nr PR>` → weryfikuje twierdzenia i PR-y Claude'a.

Żaden nie zmienia statusu cudzego znaleziska bez dowodu z kodu. Oszczędzanie limitu:
`.antigravityignore`, workflowy w `.agent/workflows/`, skille w `.agent/skills/`.

## Zasady

- **Nie pushuj na `main`.** Gałąź + pull request; CI (testy, mypy, skan CVE) musi być zielone.
- **Żadnych zapisów do produkcyjnej bazy** ani wywołań, które wysyłają wiadomości (Telegram).
- Zgłoszenia najlepiej jako GitHub Issues: plik:linia, co jest źle, jak to odtworzyć.
- Teksty o pieniądzach / regulaminie / marketingu: zero linków afiliacyjnych i zachęt do gry
  (ustawa hazardowa, art. 29) i zero obietnic skuteczności typów — skonsultuj z Jakubem przed zmianą.
