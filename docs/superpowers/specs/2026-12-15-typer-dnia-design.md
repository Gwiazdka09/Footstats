# Typer dnia (admin) — „Ty kontra system” na kartce

- Data: 2026-12-15
- Status: **SZKIC — czeka na akceptację użytkownika** (części 1–2 przedstawione 15.12 ~02:10,
  odpowiedź: „może być w GUI tylko dla admina”; części 3–4 dopisane bez rozmowy).
- Perspektywy: Claude + Gemini (`agy`, odpowiedź 15.12 — skrót w sekcji 9).

## 1. Cel

Użytkownik (admin) typuje mecze dnia „na kartce” — bez pieniędzy — i porównuje swój wynik
z trzema stronami: **Model** (Poisson/DC + ensemble), **LLM** (Groq `_zapytaj_typera`)
i **Rynek** (faworyt bukmachera). Ma przy tym widzieć podpowiedzi (model, LLM, kursy),
bo chce się nimi inspirować — a pomiar ma uczciwie odnotować, czy je widział.

Nie jest celem: udowodnienie przewagi nad rynkiem, prawdziwe stawki, publiczny ranking.

## 2. Ograniczenia (z reguł projektu)

- **Widok wyłącznie dla admina** (decyzja użytkownika 15.12). Zwykły użytkownik nie widzi
  zakładki, API zwraca 403 (`require_admin`, `api/auth.py:436`). Dzięki temu nie łamie się
  zasada „nasze typy nie pokazują się w GUI poza kreatorem”.
- Rynki: **v1 = 1X2, Over/Under 2.5, BTTS (tak/nie)** — tylko te mają realne kursy
  w źródłach (`core/rynki.py:26-44`, Bzzoiro). Pozostałe odmrożone rynki (1X/X2/12,
  O/U 0.5/1.5/3.5/4.5) wymagają nowego źródła kursów → v2. **Do potwierdzenia przez
  użytkownika** (chciał pełną listę odmrożonych rynków).
- Typer **nie zmienia modelu** — tylko czyta jego wyjście. Zamrożenie/odmrożenie nie dotyczy.
- Zero pieniędzy, zero linków/logotypów bukmacherów, zero obietnic skuteczności.
  Stały dopisek w widoku: „Model nie bije rynku (zmierzone). To pomiar, nie porada.”
- Brak nowych jobów Cloud Run — rozliczenie dopięte do istniejącego wieczornego.

## 3. Źródło danych dnia — tabela `typer_mecze_dnia` (NOWE, po przeglądzie Gemini)

Dziś nie ma w bazie jednego miejsca z meczami dnia + kursami + typami: `model_log`
obcina datę do dnia (brak godziny do blokady), nie trzyma kursów, a `odds_snapshots`
pokrywa 3 ligi pilota. Dlatego faza final (`daily_phases`) zapisuje migawkę:

| Kolumna | Opis |
|---|---|
| `match_key` | kanoniczny klucz: `YYYY-MM-DD|home_norm|away_norm` (normalizacja nazw ta sama co w rozliczaniu kuponów) |
| `home`, `away`, `liga`, `kickoff_utc` | pełna data i godzina UTC |
| `kursy_json` | `{"1X2": {"1":..,"X":..,"2":..}, "OU2.5": {"over":..,"under":..}, "BTTS": {"tak":..,"nie":..}}` |
| `model_json` | prawdopodobieństwa modelu per opcja (te same rynki) |
| `llm_json` | **surowy** typ LLM sprzed `_nadpisz_tip_modelem` (NULL dla meczów, których LLM nie widział — LLM dostaje max 5 meczów, `ai/analyzer.py:934`) |
| `zapisano` | timestamp |

Upsert po `match_key` (drugi przebieg final aktualizuje kursy do chwili startu meczu).
To zapis tylko do odczytu przez Typer — nie zmienia predykcji ani kuponów.

**Typ modelu** dla rynku = opcja z najwyższym prawdopodobieństwem modelu (argmax per rynek).
**Typ LLM** — tylko surowy (`GROQ_TIP_OVERRIDE` podmienia `ai_tip` argmaxem modelu,
`ai/analyzer.py:969-973`, więc `predictions.ai_tip` NIE jest głosem LLM).

## 3a. Widok (zakładka „Typer” w `AdminPanelView`)

Lista meczów z `typer_mecze_dnia` na dziś. Każdy mecz = `glass-card`:

| Strona | Co widać | Domyślnie |
|---|---|---|
| Rynek | kurs + % bez marży (normalizacja 1/kurs) dla wybranego rynku | widoczne |
| Model | typ + % | ukryte |
| LLM | typ + jedno zdanie uzasadnienia (jeśli jest) | ukryte |
| Ty | przyciski typów dla rynków z sekcji 2 | — |

- Przełącznik **„pokaż podpowiedzi”** per mecz (domyślnie ukryte = „najpierw mój typ”).
  Odsłonięcie to osobne wywołanie API zapisujące w bazie **nieodwracalne** `odslonieto_o`
  dla (user, mecz) — zanim GUI dostanie typy Model/LLM. Nie ufamy fladze od klienta.
- Jeden typ na (mecz, rynek). Można zmienić do gwizdka; zapis ostatniej wersji + godzina.
- Po starcie meczu karta zablokowana. **Blokadę sprawdza serwer** (kickoff z danych meczu),
  GUI tylko ją odzwierciedla.
- Mecz bez kursu na danym rynku → przycisk tego rynku nieaktywny („brak kursu”).

## 4. Dane — tabela `typer_typy` (migracja w `db/migrations.py`)

| Kolumna | Opis |
|---|---|
| `id`, `user_id` | admin, który typuje |
| `match_key`, `home`, `away`, `kickoff_utc`, `liga` | identyfikacja meczu |
| `rynek`, `wybor` | np. `1X2`/`1`, `OU2.5`/`over`, `BTTS`/`tak` |
| `kurs_klik` | kurs wybranej opcji w chwili kliknięcia (snapshot) |
| `kursy_klik_json` | wszystkie kursy tego rynku w chwili kliknięcia (do Rynku i % bez marży) |
| `model_wybor`, `model_p` | typ i % modelu zamrożone w chwili kliknięcia |
| `llm_wybor` | typ LLM zamrożony w chwili kliknięcia (NULL gdy LLM nie typował tego rynku) |
| `widzial_podpowiedzi` | bool — wyliczane przez serwer: `odslonieto_o` istnieje i jest ≤ chwili zapisu typu |
| `utworzono`, `zmieniono` | timestampy UTC |
| `wynik_meczu`, `kursy_zamkniecia_json` | po meczu (wszystkie opcje rynku — CLV liczony per strona) |
| `rozl_ty`, `rozl_model`, `rozl_llm`, `rozl_rynek` | zysk w jednostkach per strona |
| `status` | `OTWARTY` / `ROZLICZONY` / `VOID` |
| unikalność | `(user_id, match_key, rynek)` |

Osobna mała tabela `typer_odsloniecia (user_id, match_key, odslonieto_o)`, PK `(user_id, match_key)`,
tylko INSERT (`ON CONFLICT DO NOTHING`).

Zasady rozliczenia (uczciwość — sugestia Gemini):
- Każda strona dostaje **1 jednostkę** i jest rozliczana po **kursie SWOJEJ opcji** z tego
  samego snapshotu `kursy_klik_json`: wygrana = `kursy_klik_json[wybór_strony] − 1`,
  przegrana = `−1`. Nigdy kursy z innej godziny.
- **Rynek** = opcja z najniższym kursem w snapshocie (faworyt). Remis najniższych kursów → `NULL`.
- Strona bez typu na danym rynku (np. LLM nie widział meczu) → `NULL` (nie liczone, nie zero).
- **VOID** (`0` dla wszystkich): mecz odwołany/przełożony albo brak wyniku po 3 dniach
  (wzór: `VOID_AFTER_DAYS`, `core/coupon_settlement.py:49`). Wynik po 90 min — dogrywka
  i karne się nie liczą (tak jak `utils/betting.py:173-178` dla zakładów).
- Mapowanie `(rynek, wybór)` → napis typu dla istniejącego `oblicz_tip_correct`
  (`utils/betting.py:142`): `1X2/1→"1"`, `OU2.5/over→"Over 2.5"`, `BTTS/tak→"BTTS"`,
  `BTTS/nie→"BTTS No"` itd. — jedna jawna tabela + test.
- Po rozliczeniu wiersz jest niezmienny (UPDATE z warunkiem `status='OTWARTY'`).

## 5. API (wszystko `Depends(require_admin)`)

- `GET /api/admin/typer/dzis` — mecze dnia + kursy + moje typy. Model/LLM zwracane
  **tylko dla meczów już odsłoniętych**.
- `POST /api/admin/typer/odslon` — `{match_key}` → zapis `typer_odsloniecia`, zwraca Model/LLM.
- `POST /api/admin/typer/typ` — `{match_key, rynek, wybor}`.
  Serwer: sprawdza kickoff (≥ teraz, inaczej 409), rynek na liście dozwolonych (422),
  bierze kurs i typy Model/LLM **z własnych danych** (klient nie podaje kursu).
- `GET /api/admin/typer/wyniki?okres=tydzien|wszystko` — tabela 4 stron + podziały.

## 6. Rozliczanie

Funkcja `rozlicz_typer(conn)` wołana z istniejącego rozliczania wieczornego
(`evening_agent` / `coupon_settlement` — miejsce do ustalenia w planie). Wynik meczu
z tego samego źródła co kupony. Brak wyniku → zostaje do następnego przebiegu;
awaria źródła → liczona jako błąd i logowana (tak jak po poprawce core-3 G1).
Kursy zamknięcia: `scrapers/closing_odds.py` (1X2 i OU2.5, 13 lig; zaległe dociąga
`core/clv_zalegle`). BTTS i ligi spoza listy → CLV `NULL`. CLV nie blokuje rozliczenia.

## 7. Wyniki (widok)

- Tabela: Ty / Model / LLM / Rynek → zysk (j.), trafność %, średni kurs, CLV.
- Okres: tydzień i łącznie. Przy **n < 200** stała etykieta „za mała próba — to może być
  przypadek” + przedział ufności (bootstrap **klastrowany po meczu**, 1000 losowań —
  kilka rynków jednego meczu nie jest niezależnych).
- `n` pokazywane **osobno per strona** (LLM będzie miał dużo mniej). Przełącznik
  „tylko wspólne typy” = porównanie wyłącznie tam, gdzie wszystkie strony mają typ.
- Podziały: „wbrew modelowi/rynkowi” vs „zgodnie”; „po podpowiedziach” vs „bez”.
- Bez zwycięzcy tygodnia, pucharków itp.

## 8. Błędy i testy

Błędy:
- Brak danych dnia (pipeline nie przeszedł) → pusta lista + komunikat, nie 500.
- Brak kursu → rynek nieaktywny; brak modelu/LLM → „brak typu”.
- Typ po gwizdku → 409; nie-admin → 403; zły rynek → 422.

Testy (TDD, pytest):
- blokada po kickoffie (serwer), 403 dla nie-admina, 422 dla rynku zamrożonego;
- snapshot: kurs/Model/LLM zapisują się z danych serwera, nie od klienta;
- rozliczenie 4 stron po tym samym snapshocie, Rynek = najniższy kurs, NULL ≠ 0;
- idempotencja rozliczenia (drugi przebieg nic nie zmienia);
- wyniki: etykieta małej próby przy n<200, podziały po `widzial_podpowiedzi`.
- GUI: screenshot Playwright desktop + mobile (`footstats-gui-verifier`).
- Alarm końcowy w `core/alarmy_jakosci`: typy `OTWARTY` > 4 dni po meczu (VOID po 3 dniach
  zamyka normalne przypadki, więc alarm łapie tylko zepsute rozliczanie).
- migawka dnia: surowy LLM zapisany PRZED nadpisaniem modelem; upsert nie dubluje meczu.
- odsłonięcie: GET nie zwraca Model/LLM przed `odslon`; `widzial_podpowiedzi` liczy serwer.

## 8a. Otwarte pytania do użytkownika (7:00)

1. v1 tylko 1X2 / O/U 2.5 / BTTS (realne kursy), reszta rynków w v2 — OK?
2. Strona „LLM” = surowy głos Groqa tylko dla ~5 meczów dziennie (tyle widzi). OK, czy
   LLM ma dostać osobne, tanie zapytanie o wszystkie mecze dnia (koszt Groq)?

## 9. Perspektywa Gemini (skrót)

Zgodne z projektem: płaska stawka po wspólnym snapshocie; trafność sama myli; tydzień = szum,
sygnał od ~200–300 typów; flaga podejrzenia podpowiedzi + podział „wbrew/zgodnie”;
nie dokładać danych live ani scraperów Sofascore/Transfermarkt.
Przegląd szkicu (15.12 ~02:30) — przyjęte i zweryfikowane w kodzie: rozliczanie stron po
kursie WŁASNEJ opcji; odsłonięcie zapisywane przez serwer; CLV per opcja; remis faworyta;
bootstrap klastrowany; brak w bazie migawki dnia (→ sekcja 3); `ai_tip` ≠ surowy LLM;
kursy tylko 1X2/OU2.5/BTTS; kanoniczny `match_key` i mapowanie typów; reguła VOID.
Odłożone na później: The Odds API (Pinnacle jako czysty rynek/CLV), ClubElo, Open-Meteo.

## 10. Poza zakresem

Dane live, nowe źródła danych, prawdziwe pieniądze, Telegram, dostęp dla zwykłych
użytkowników, zmiany w modelu.
