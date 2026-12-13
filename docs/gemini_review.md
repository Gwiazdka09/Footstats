# Tablica przeglądu: Gemini ↔ Claude

Gemini dopisuje znaleziska (`/review-modul`, `/sprawdz-claude`), Claude je weryfikuje i naprawia.
Protokół i statusy: `GEMINI.md`, sekcja „Współpraca z Claude”.

Role: Claude = główny programista. Gemini = druga perspektywa (błędy + własne pomysły).

Statusy znalezisk `G-…`: `OTWARTE` → `POTWIERDZONE` / `ODRZUCONE — <powód, plik:linia>` → `NAPRAWIONE — PR #<nr>`.
Statusy pomysłów `P-…`: `NOWY` → `PRZYJĘTY — PR #<nr>` / `ODŁOŻONY — <dlaczego>` / `ODRZUCONY — <dlaczego>`.

<!-- Nowe sekcje dopisuj poniżej, nie nadpisuj istniejących. -->


## db (2026-12-13)

Przejrzane pliki: `src/footstats/db/schema.py` (7809 B), `src/footstats/db/migrations.py` (29162 B).
Pliki nieprzeczytane: brak (`src/footstats/db/__init__.py` ma 0 B).

### G-db-1 · `_exec_statements` połyka każdy błąd SQL i oznacza migrację jako wykonaną
- Status: NAPRAWIONE — PR #129 (waga: wysoka). sprawdzone uruchomieniem: brak tabeli i błąd składni przechodzą bez wyjątku (migrations.py:37-40), a wersja i tak trafia do `schema_migrations` (:563). Uwaga do naprawy: daily_agent.py:999-1000 i evening_agent.py:465-466 nie łapią `psycopg2.Error`, więc samo rzucenie wyjątku wywróci cały job
- Miejsce: src/footstats/db/migrations.py:37-40 (oraz :15, :561-567)
- Kod:
  ```python
  except _DB_ERRORS as e:
      conn.execute("ROLLBACK TO SAVEPOINT mig_stmt")
      conn.execute("RELEASE SAVEPOINT mig_stmt")
      _log.warning("SQL ignored in %s (idempotent): %s", dialect, e)
  ```
- Problem: `_DB_ERRORS` łapie całe `psycopg2.Error` i `sqlite3.Error`, a nie tylko błędy „kolumna/tabela już istnieje”. Każdy realny błąd (błąd składni, deadlock, `lock_timeout`, brak tabeli/uprawnień, naruszenie constraintu) zostaje wycofany do savepointa i zalogowany jedynie jako `WARNING`, po czym `run_migrations()` (`:563-567`) i tak wpisuje wersję do `schema_migrations`. Taka migracja nigdy nie wykona się ponownie, zostawiając bazę cicho w połowie zmigrowaną (wbrew komentarzowi w `:346-347`).
- Pewność: wysoka

### G-db-2 · Nieprawidłowa składnia `ADD COLUMN IF NOT EXISTS` w migracjach SQLite
- Status: NAPRAWIONE — PR #129 (waga: niska). SQLite zwraca `near "EXISTS": syntax error`, kolumny `user_id` nie powstają. Bez skutku na produkcji: utils/db.py:143-145 łączy się wyłącznie z Postgresem, więc gałąź SQLite działa tylko w testach
- Miejsce: src/footstats/db/migrations.py:77-86 (oraz :142)
- Kod:
  ```python
  "ALTER TABLE bankroll_state ADD COLUMN IF NOT EXISTS user_id INTEGER REFERENCES users(id)",
  "UPDATE bankroll_state SET user_id = 1 WHERE user_id IS NULL",
  "CREATE UNIQUE INDEX IF NOT EXISTS idx_bankroll_state_user ON bankroll_state(user_id)",
  ```
- Problem: SQLite nie obsługuje `IF NOT EXISTS` w `ALTER TABLE ... ADD COLUMN` (rzuca `OperationalError: near "NOT": syntax error`). Kolumny `user_id` dla `bankroll_state`, `bankroll_history` i `bot_settings` nie ma w `schema.py`, więc przez `G-db-1` dodanie kolumn, `UPDATE` i utworzenie indeksów cicho padają, a migracja 2 zostaje oznaczona jako wykonana. Dodatkowo wersja SQLite migracji 2 nie zdejmuje `CHECK (id = 1)` z `bankroll_state` ani `PRIMARY KEY (key)` z `bot_settings` (jak robi wersja PG w `:251,:258`).
- Pewność: wysoka

### G-db-3 · `seed_admin_user()` zostawia `is_admin = FALSE` dla `FOOTSTATS_USER != 'admin'` i łamie SQLite
- Status: ODRZUCONE — mechanizm opisany poprawnie, ale `seed_admin_user()` jest wołane drugi raz po wszystkich migracjach (api/main.py:136, manage.py:64) i ustawia wtedy `is_admin = TRUE` (migrations.py:601-608). Część o SQLite nieosiągalna: utils/db.py:143-145 to tylko Postgres
- Miejsce: src/footstats/db/migrations.py:596-618 (oraz :279, :572-573)
- Kod:
  ```python
  import psycopg2.errors as _pg_errors
  ...
  except _pg_errors.UndefinedColumn:
      # is_admin column not yet added (pre-migration v4) — will be set by v4
  ```
- Problem: (1) Gdy na świeżej bazie `FOOTSTATS_USER` != `'admin'`, wywołanie `seed_admin_user()` po migracji 1 wpada w `UndefinedColumn` i zapisuje usera bez `is_admin`, a migracja 4 (`:101,:279`) ustawia `is_admin = TRUE` wyłącznie `WHERE username = 'admin'` — seeded admin kończy `run_migrations()` z `is_admin = FALSE`. (2) Bezwarunkowy `import psycopg2.errors` i łapanie wyłącznie `_pg_errors.UndefinedColumn` kłóci się z opcjonalnością `psycopg2` (`:16`) i wysypuje się na SQLite (`sqlite3.OperationalError` / `ModuleNotFoundError`).
- Pewność: wysoka

### G-db-4 · `coupons.user_id` na świeżej bazie nigdy nie dostaje klucza obcego `REFERENCES users(id)`
- Status: POTWIERDZONE (waga: niska) — dotyczy świeżej bazy, gdzie schema.py:51 działa przed migracją 2. Brak FK w schema.py jest świadomy (:48-49), ale nic go później nie dodaje. Stan bazy produkcyjnej NIE był sprawdzany
- Miejsce: src/footstats/db/schema.py:51 (oraz src/footstats/db/migrations.py:248)
- Kod:
  ```sql
  user_id          INTEGER,
  -- migrations.py:248:
  ALTER TABLE coupons ADD COLUMN IF NOT EXISTS user_id INTEGER REFERENCES users(id)
  ```
- Problem: `schema.py` tworzy `coupons.user_id` bez FK (bo `users` jeszcze nie istnieje), a migracja 2 używa `ADD COLUMN IF NOT EXISTS`. W PostgreSQL dla istniejącej kolumny całe polecenie `ADD COLUMN` (włącznie z inline `REFERENCES users(id)`) jest pomijane jako no-op, więc świeża baza nigdy nie ma FK z `coupons.user_id` do `users(id)`.
- Pewność: wysoka

### G-db-5 · `_detect_dialect()` po dowolnym błędzie Postgresa przełącza runner na SQLite
- Status: NAPRAWIONE — PR #129 (potwierdzone częściowo, waga: niska). zła klasyfikacja i brak `rollback()` są prawdą, ale migracje SQLite NIE ruszą na Postgresie: po błędzie SQL `_ensure_migrations_table` (migrations.py:549) pada na `InFailedSqlTransaction` (sprawdzone atrapą połączenia). Realny skutek: mylący komunikat zamiast prawdziwej przyczyny
- Miejsce: src/footstats/db/migrations.py:43-49
- Kod:
  ```python
  try:
      conn.execute("SELECT version()")
      return "postgresql"
  except Exception:  # noqa: BLE001 — DB probe, driver-specific exceptions vary
      return "sqlite"
  ```
- Problem: Chwilowy błąd połączenia/uprawnień na PostgreSQL nie przerywa startu z realnym wyjątkiem, tylko klasyfikuje bazę jako `"sqlite"` — uruchamiając SQLite-owe migracje przeciwko Postgresowi i pomijając `_utwardz_supabase()` (`:575`). Po błędzie SQL na połączeniu PG brakuje też `rollback()`, więc transakcja zostaje w stanie `InFailedSqlTransaction`.
- Pewność: średnia

### G-db-6 · Zduplikowany indeks na `coupons(user_id)` o różnych nazwach
- Status: POTWIERDZONE (waga: niska) — schema.py:57 i migrations.py:250; ten sam indeks tworzy też coupon_tracker.py:65. Koszt to zbędny zapis przy każdym kuponie, nie błąd wyników
- Miejsce: src/footstats/db/schema.py:57 (oraz src/footstats/db/migrations.py:250)
- Kod:
  ```sql
  CREATE INDEX IF NOT EXISTS idx_coupon_user    ON coupons(user_id);
  -- migrations.py:250:
  CREATE INDEX IF NOT EXISTS idx_coupons_user ON coupons(user_id)
  ```
- Problem: Różnica w nazwie (`idx_coupon_user` vs `idx_coupons_user`) powoduje utworzenie dwóch identycznych indeksów B-tree na tej samej kolumnie na każdej świeżej bazie.
- Pewność: wysoka

### P-db-1 · Transakcyjny advisory lock (`pg_advisory_xact_lock`) w `run_migrations()` zamiast wyścigów na `ALTER TABLE`
- Status: PRZYJĘTY — PR #129. Po wzięciu locka wersję trzeba sprawdzić ponownie w tej samej transakcji
- Miejsce: src/footstats/db/migrations.py:542-578
- Pomysł: Na początku wykonania pojedynczej migracji (albo całej pętli w jednej transakcji) na PostgreSQL wziąć `SELECT pg_advisory_xact_lock(<stały_klucz>)` i po uzyskaniu locka sprawdzić w `schema_migrations`, czy wersja nie została już zapisana przez równoległy kontener (API vs Cloud Run Job).
- Zysk: Eliminuje równoczesne wyścigi na DDL/backfillach i pozwala bezpiecznie zawęzić `_exec_statements` wyłącznie do kodów „obiekt już istnieje” (`pgcode` `42701`/`42P07`/`42710`) bez ryzyka crashu przy równoległym starcie kontenerów. `pg_advisory_xact_lock` (zamiast sesyjnego) jest bezpieczny pod PgBouncer transaction-pooling.
- Koszt/ryzyko: mały — kilka linii SQL w `run_migrations()`, bez wpływu na istniejące wpisy w `schema_migrations`.

### P-db-2 · Usunięcie ręcznej duplikacji migracji 1–16 między dialektami SQLite i PostgreSQL
- Status: ODŁOŻONY — rozjazd dialektów nie dotyka produkcji (utils/db.py:143-145). Jeśli już, prościej usunąć gałąź SQLite niż budować wspólne helpery
- Miejsce: src/footstats/db/migrations.py:52-428
- Pomysł: Zastąpić dwie osobne, ~370-liniowe listy migracji jedną definicją ze wspólnymi helperami dla różnic składni (`AUTO_PK`, `ADD COLUMN`, `DOUBLE PRECISION`/`REAL`), albo — skoro `utils.db.connect()` obsługuje wyłącznie PostgreSQL — wydzielić minimalny schemat lokalnego SQLite wyłącznie dla narzędzi backtestowych.
- Zysk: Zamyka źródło rozjazdów między dialektami (jak `G-db-2`) i upraszcza dodawanie kolejnych migracji (17–19 już musiały rezygnować z `IF NOT EXISTS`, żeby współdzielić kod).
- Koszt/ryzyko: średni — wymaga weryfikacji testów uruchamiających migracje na SQLite, ale nie zmienia numeracji ani efektu migracji na produkcji.


## api (2026-12-13)

Przejrzane pliki (8): `src/footstats/api/main.py`, `src/footstats/api/auth.py`, `src/footstats/api/limiter.py`, `src/footstats/api/cron_auth.py`, `src/footstats/api/routes/coupons.py`, `src/footstats/api/routes/admin_users.py`, `src/footstats/api/routes/bankroll.py`, `src/footstats/api/routes/settings.py`.
Pliki nieprzeczytane: `src/footstats/api/walidacja_konta.py`, `src/footstats/api/routes/admin_opisy.py`, `src/footstats/api/routes/analyses.py`, `src/footstats/api/routes/model_stats.py`, `src/footstats/api/routes/status.py`, `src/footstats/api/routes/terminarz.py`, `src/footstats/api/routes/user_stats.py` (oraz pliki statyczne/HTML: `preview.html`, `polityka_prywatnosci.html`, `regulamin.html`, `static/legal.css`).

### G-api-1 · `GET /api/stats/coupon-summary` szuka statusów `"WIN"`/`"LOSS"` zamiast `"WON"`/`"LOST"` i liczy serię od tyłu
- Status: NAPRAWIONE — PR #130. Potwierdzone; GUI nie używa tego endpointu, więc użytkownicy tego nie widzieli
- Miejsce: coupons.py:360-384 (oraz `:341-346`)
- Kod:
  ```python
  if st == "WIN":
      stats["win_count"] += cnt
      stats["total_return"] += ret
  elif st == "LOSS":
      stats["loss_count"] += cnt
  ```
- Problem: Zarówno `core/coupon_tracker.py:11-12` (`STATUS_WON = "WON"`, `STATUS_LOST = "LOST"` — w `VALID_STATUSES` w ogóle nie ma `"WIN"`/`"LOSS"`), jak i `set_coupon_result()` (`coupons.py:697`) zapisują do bazy `"WON"` i `"LOST"` (sam `_SZABLON_RANKINGU` w `coupons.py:815` sprawdza `IN ('WON','WIN')`). W efekcie na produkcji `get_coupon_summary` wlicza stawki wszystkich kuponów (również `ACTIVE`/`PENDING`/`VOID`) do `total_stake`, ale dla kuponów `WON`/`LOST` nie nalicza `win_count`, `loss_count` ani `total_return` — zwracając `win_count = 0`, `total_return = 0.0` i `roi_percent = -100.0`. Dodatkowo `streak_rows` (`:341-346`) jest sortowane `ORDER BY created_at DESC` (od najnowszych), więc pętla zerująca `current = 0` na pierwszym nie-wygranym wierszu zwraca serię z *najstarszego* końca okna 20 kuponów zamiast bieżącej.
- Pewność: wysoka

### G-api-2 · Nieautoryzowane zatruwanie cache'u publicznego rankingu (`vary_by` pomija `limit` i `min_coupons`)
- Status: NAPRAWIONE — PR #130. Potwierdzone (coupons.py:840, :965)
- Miejsce: coupons.py:839-841 (oraz `:964-966`)
- Kod:
  ```python
  @router.get("/leaderboard")
  @cached_response(ttl_seconds=1800, vary_by=["sort", "days"])
  def get_leaderboard(min_coupons: int = 2, limit: int = 20, sort: str = "win_rate", days: int = 0):
  ```
- Problem: Ponieważ ani `get_leaderboard`, ani `get_user_shared_coupons` (`:964-966`, `vary_by=["username"]`) nie przyjmują `request: Request`, `core/response_cache.py:50-56,176` buduje klucz cache wyłącznie z nazwy funkcji i pól z `vary_by`, całkowicie ignorując `limit` oraz `min_coupons`. Oba endpointy są publiczne (bez auth) i mają długi TTL (30 min i 10 min). Skutek na produkcji: dowolny anonimowy klient wysyłając `GET /api/leaderboard?limit=0` (albo `min_coupons=9999`) lub `GET /api/leaderboard/<user>/coupons?limit=0` na zimnym cache'u zapisuje pustą listę `[]` i serwuje pusty ranking / puste kupony wszystkim użytkownikom przez 10–30 minut.
- Pewność: wysoka

### G-api-3 · `POST /api/coupon/place` pomija limity rozmiaru nóg/tekstów i ma wyścig TOCTOU na `bankroll_state`
- Status: NAPRAWIONE — PR #130. Potwierdzone; blokada `FOR UPDATE` niesprawdzona na prawdziwym Postgresie
- Miejsce: coupons.py:528-583 (por. `:180-196`, `:240-273`)
- Kod:
  ```python
  row = conn.execute(
      "SELECT balance FROM bankroll_state WHERE user_id = ?", (user_id,)
  ).fetchone()
  balance = float(row["balance"]) if row else 0.0
  if req.stake_pln > balance:
  ```
- Problem: (1) Limity z audytu (`_MAX_NOG_KUPONU = 30`, `_MAX_TEXT_LEN = 120`) zostały dodane w `_validate_manual_coupon` (`:240,269`), ale `place_coupon` (`PlaceCouponRequest`/`SelectionItem`) nie ogranicza ani liczby elementów w `req.selections`, ani długości pól `home`, `away`, `tip`. Z otwartą rejestracją jedno żądanie może zapisać wielomegabajtowy `legs_json` (i `bankroll_history.description`), powodując 504 przy późniejszym `GET /api/coupons`. (2) Sprawdzenie salda i `UPDATE bankroll_state SET balance = ?` (`:575`) nie używają `FOR UPDATE` ani atomowego `UPDATE ... SET balance = balance - ? WHERE user_id = ? AND balance >= ?` — dwa równoległe żądania `POST /api/coupon/place` czytają ten sam `balance`, oba przechodzą walidację i tworzą kupony, a drugi `UPDATE` nadpisuje saldo pierwszego (podwójne wydanie bankrollu i rozjazd `bankroll_history`).
- Pewność: wysoka

### G-api-4 · `POST /api/bankroll` przepuszcza `NaN`/`Infinity`, psując stan konta i omijając kontrolę bankrollu
- Status: NAPRAWIONE — PR #130 (NaN, nieskończoność, górna granica). Ręczna korekta salda nadal nie trafia do `bankroll_history`
- Miejsce: bankroll.py:21-34 (oraz skutek w coupons.py:548)
- Kod:
  ```python
  @router.post("/bankroll")
  def update_bankroll(data: BankrollUpdate, user_id: int = Depends(require_auth)):
      if data.balance < 0:
          raise HTTPException(status_code=400, detail="Saldo nie może być ujemne")
  ```
- Problem: `BankrollUpdate.balance` jest zwykłym `float` bez sprawdzenia `math.isfinite` ani górnego limitu (inaczej niż `coupons.py:207-215`). W Pythonie `float("nan") < 0` i `float("inf") < 0` dają `False`, a PostgreSQL zapisuje `NaN`/`Infinity` w kolumnie `DOUBLE PRECISION`/`REAL` (commit wykonuje się przed serializacją odpowiedzi JSON, która dopiero potem rzuca 500 `Out of range float values`). Skutek na produkcji: użytkownik może zapisać `NaN` jako saldo, co trwale psuje odpowiedzi JSON korzystające z salda (500), a w `place_coupon` (`coupons.py:548`) warunek `req.stake_pln > float("nan")` daje `False` — całkowicie omijając sprawdzenie wystarczającego bankrollu. Dodatkowo `update_bankroll` nie dopisuje ręcznej korekty do `bankroll_history`, przez co wykres historii rozjeżdża się z bieżącym saldem.
- Pewność: wysoka

### G-api-5 · `POST /api/settings` nie unieważnia 30-minutowego cache'u `GET /api/settings`
- Status: NAPRAWIONE — PR #130. Przy okazji: nagłówek `max-age` pozwalał przeglądarce podać dane konta innemu użytkownikowi tego samego komputera; teraz `no-store`
- Miejsce: settings.py:31-33 oraz :64-83
- Kod:
  ```python
  @router.get("/settings")
  @cached_response(ttl_seconds=1800, vary_by=["user_id"])
  def get_settings(user_id: int = Depends(require_auth)):
  ```
- Problem: `update_settings` (`POST /api/settings`) zapisuje zmiany do `bot_settings`, ale w przeciwieństwie do mutujących endpointów w `routes/coupons.py` (`:585,615,751,771,957`) nie wywołuje `clear_response_cache()`. Skutek na produkcji: po zapisaniu nowych ustawień (np. `kelly_fraction`, progów) użytkownik dostaje `200 OK`, ale po odświeżeniu lub ponownym wejściu w Ustawienia `GET /api/settings` nadal zwraca stare wartości z cache'u nawet przez 30 minut (`X-Cache: HIT`).
- Pewność: wysoka

### G-api-6 · Logowanie e-mailem i reset hasła nie normalizują wielkości liter ani spacji w `email`
- Status: NAPRAWIONE — PR #130. Potwierdzone (auth.py:113, :575-580)
- Miejsce: auth.py:249-251 oraz :575-580 (por. `:64`)
- Kod:
  ```python
  user = get_user_by_username(req.username)
  if not user and "@" in req.username:
      user = get_user_by_email(req.username)
  ```
- Problem: `RegisterRequest.email_valid` (`auth.py:64`) normalizuje adres przez `v.strip().lower()`, więc w PostgreSQL wszystkie adresy są małymi literami. Natomiast `login` (`:251`) i `ForgotPasswordRequest.email_valid` (`:578-580`) przekazują e-mail do `WHERE email = ?` bez `.strip().lower()` (w PG porównanie `=` rozróżnia wielkość liter). Skutek na produkcji: na telefonach (autokapitalizacja pierwszej litery, np. `Jan@gmail.com`) lub po wklejeniu ze spacją logowanie e-mailem zwraca `401`, a `/api/auth/forgot-password` po cichu nie znajduje konta i zwraca generyczne `200` bez wysłania maila — użytkownik nie może odzyskać hasła i nie widzi żadnego błędu.
- Pewność: wysoka

### P-api-1 · Unieważnianie cache'u per-user / per-prefiks zamiast globalnego `clear_response_cache()`
- Status: ODŁOŻONY — sensowne, ale bez pomiaru nie wiadomo, czy globalne czyszczenie cache w ogóle przeszkadza przy obecnym ruchu
- Miejsce: coupons.py:585,615,751,771,957 (oraz `src/footstats/core/response_cache.py:228-246`)
- Pomysł: Zamiast czystego hasha MD5 jako klucza w `response_cache.py` dodać jawny prefiks `f"{func.__name__}:{user_id}:"`, dzięki czemu `clear_response_cache(prefix=...)` zadziała selektywnie. Zapis kuponu przez jednego użytkownika czyściłby tylko jego wpisy (`coupons`, `coupon-summary`), a zmiana `shared`/`leaderboard_opt_in` dodatkowo prefiks `leaderboard` — bez czyszczenia współdzielonego `/api/matches/today` (10 min TTL) ani cache'u innych użytkowników.
- Zysk: Zapis kuponu jednego użytkownika nie wymusza ponownego pobierania kilku stron z Bzzoiro API dla wszystkich pozostałych (mniejsze ryzyko 504 i zużycia limitu Bzzoiro); efekt mierzalny przez udział `X-Cache: HIT` i liczbę zapytań do Bzzoiro w logach Cloud Run.
- Koszt/ryzyko: mały — kilka linii w `response_cache.py` + przekazanie prefiksu w istniejących wywołaniach `clear_response_cache(...)`.

### P-api-2 · Jedno źródło prawdy dla `ENV` w `main.py` i jawne granice `Query(...)` dla `limit`/`days`
- Status: PRZYJĘTY częściowo — PR #130 (zakresy `limit`/`days`). Część o `ENV` odłożona: produkcja ustawia `ENV` w cd.yml:120
- Miejsce: main.py:145,372,389, coupons.py:307,327,841,966, bankroll.py:41
- Pomysł: (1) Zastąpić trzy osobne odczyty `os.environ.get("ENV", ...)` w `main.py` jedną funkcją `_czy_produkcja()` z bezpiecznym domyślnym `"production"` — dziś `_mcp_enabled()` (`:393`) ma domyślnie `"" != "production"` (`True`), więc brak `ENV` uruchamia `/mcp` mimo że `/docs` i `/metrics` domyślnie zakładają produkcję (na Cloud Run chroni przed tym wyłącznie `cd.yml:120`). (2) Dodać `Query(default=..., ge=1, le=...)` do parametrów `limit` i `days` w `coupons.py` i `bankroll.py`, bo ujemny `limit` daje dziś 500 z Postgresa (`InvalidRowCountInLimitClause`), a duże `days` w `get_coupon_summary` rzuca nieobsłużony `OverflowError` z `timedelta`.
- Zysk: Eliminuje klasę błędów 500 ze zniekształconych query stringów (422 zamiast 500 w Sentry) oraz usuwa rozjazd fail-open/fail-closed dla zmiennej `ENV` przy starcie API poza `cd.yml`.
- Koszt/ryzyko: mały — brak zmiany kontraktu dla poprawnych zapytań, kilka adnotacji `Query` i jeden helper w `main.py`.
