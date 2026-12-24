Poniżej 5 konkretnych pomysłów na uporządkowane, bezpieczne „samouczenie” części predykcyjnej (wyłącznie 1X2, DC 1X/X2/12, Over/Under 0.5–4.5, BTTS), dopasowanych do obecnej architektury: ulotnego dysku Cloud Run (zero polegania na zapisie lokalnych JSON-ów w runtime), budżetu < 14 zł/mies. (tylko istniejące joby 11:00 / 23:00, settle 06:00 i darmowy Supabase) oraz zasady **1 zmiana modelu na 1–2 tygodnie z regułą akceptacji zapisaną przed pomiarem**.

Wszystkie propozycje celują w **pokrycie, świeżość i uczciwość prawdopodobieństw** (log-loss / Brier / kalibracja), nie w bicie rynku.

---

### P-uczenie-1 · Przyrostowe dokarmianie historii z rozliczonych meczów (`model_log` → overlay w pamięci)

- **Co dokładnie:** Dziś [poisson.py](file:///F:/bot/Footstats/src/footstats/core/poisson.py) i [form.py](file:///F:/bot/Footstats/src/footstats/core/form.py) liczą siły drużyn wyłącznie z `full_dataset.parquet` wpieczonego w obraz Dockera (odświeżanego dopiero po ręcznym merge'u PR z [dataset_refresh.yml](file:///F:/bot/Footstats/.github/workflows/dataset_refresh.yml)). Wyniki rozliczone o 06:00 i 23:00 w `model_log.actual_result` leżą w Supabase, ale model ich nie widzi przez 1–4 tygodnie. Pomysł: przy starcie przebiegu w pamięci dokleić do `df_mecze` świeże, rozliczone mecze 90-minutowe z `model_log` (`match_date > max(parquet.date)` i `tip_correct IS NOT NULL`), z deterministycznym mapowaniem ligi przez `LIGI_DATASET_ALIASY` ([config.py](file:///F:/bot/Footstats/src/footstats/config.py)) i nazw drużyn przez istniejące `_kanoniczne_nazwy` ([poisson.py](file:///F:/bot/Footstats/src/footstats/core/poisson.py#L207-L246)) — bez tworzenia nowych nazw i bez zapisu na dysk. Koszt: 1 lekki `SELECT` z Supabase (~100–400 wierszy), 0 nowych usług. Flaga wyłączająca: `OVERLAY_MODEL_LOG=0`.
- **Które pliki:**
  - [quick_picks.py](file:///F:/bot/Footstats/src/footstats/core/quick_picks.py) (doklejenie overlayu zaraz po `adapt_to_prod_schema`),
  - [kalibracja_log.py](file:///F:/bot/Footstats/src/footstats/core/kalibracja_log.py) (funkcja read-only `pobierz_rozliczone_od(data_od)`),
  - [poisson.py](file:///F:/bot/Footstats/src/footstats/core/poisson.py) (współdzielone mapowanie nazw do historii),
  - [alarmy_jakosci.py](file:///F:/bot/Footstats/src/footstats/core/alarmy_jakosci.py) (alarm: wiek parquetu > 14 dni przy `0` dogranych meczach z overlayu).
- **Jak mierzyć:**
  - Offline (walk-forward na `full_dataset.parquet`): symulacja opóźnienia parquetu o 7 i 14 dni vs natychmiastowe dogrywanie wyników; sparowany multiclass log-loss i Brier (1X2) oraz binary log-loss (Over 2.5, BTTS) na meczach, dla których zmieniła się historia.
  - Na żywo: udział meczów z `model_log` dopasowanych do lig datasetu oraz sparowany log-loss na meczach z ≥ 1 dogranym spotkaniem w ostatnich 14 dniach.
- **Reguła akceptacji:**
  - Offline: w symulacji opóźnienia 7 dni poprawa log-loss 1X2 lub Over 2.5 ze statystyką $z \ge 2{,}0$ i brak istotnego pogorszenia na żadnej z 4 rodzin rynków ($z > -1{,}5$).
  - Na żywo (okno 14 dni po wdrożeniu): ≥ 80% rozliczonych wierszy z lig `LIGI_DATASETU` mapuje się poprawnie, a kontrola 20 losowych dogranych wierszy wykazuje 0 duplikatów z parquetem i 0 błędnych par drużyn. Inaczej `OVERLAY_MODEL_LOG=0` i revert.
- **Ryzyko:**
  - **Podwójne zliczenie meczu** (jeśli data między Bzzoiro a football-data różni się o 1 dzień lub inna pisownia). Mitygacja: twardy warunek `match_date > max_parquet_date + 1 dzień` albo dedup po `(kanoniczny_gosp, kanoniczny_gosc, ±2 dni)`.
  - **Brak kolumn `hst`/`ast` (strzały celne)** w `model_log` — [form.py](file:///F:/bot/Footstats/src/footstats/core/form.py#L140-L157) już obsługuje braki elegancko (`dropna` + `_domieszaj`), więc overlay zasili warstwę goli bez psucia strzałów, ale wymaga testu jednostkowego na mieszanej ramce z `NaN` w `hst`/`ast`.

---

### P-uczenie-2 · Samostrojące się wagi ensemble w Supabase (osobno per rodzina rynków, zamiast martwego JSON-a)

- **Co dokładnie:** Dziś [ensemble.py](file:///F:/bot/Footstats/src/footstats/core/ensemble.py) ma jedną stałą wagę `ENSEMBLE_MARKET_WEIGHT=0.70` dla wszystkich rynków, a [ensemble_optimizer.py](file:///F:/bot/Footstats/src/footstats/core/ensemble_optimizer.py) jest wyłączony (liczył na fabrykowanych `conf*0.9 / conf*1.1` i pisał do efemerycznego pliku na dysku). Tymczasem `model_log` **już zapisuje prawdziwe, przed-blendowe ramiona** `p_pois_*` i `p_rynek_*` ([kalibracja_log.py](file:///F:/bot/Footstats/src/footstats/core/kalibracja_log.py#L45-L48), [quick_picks.py](file:///F:/bot/Footstats/src/footstats/core/quick_picks.py#L430-L432)). Pomysł: dodać tabelę `model_params` w Supabase (migracja w [migrations.py](file:///F:/bot/Footstats/src/footstats/db/migrations.py) — `_utwardz_supabase` automatycznie włączy RLS) i uruchamiać raz w tygodniu w [evening_agent.py](file:///F:/bot/Footstats/src/footstats/evening_agent.py) kontrfaktyczną optymalizację **jednej wagi `w_rynek` na rodzinę** (osobno: 1X2, Over 2.5, BTTS; podwójna szansa dziedziczy 1X2) na kroczącym oknie rozliczonych meczów z `model_log`, z silnym ściąganiem (shrinkage, równoważność $N_0 = 200$ meczów) do priora `0.70` i twardym ograniczeniem `w_rynek ∈ [0.50, 0.95]`. Domyślnie działa w trybie **audit-only** (`aktywny=FALSE` + automatyczny test chronologiczny OOS); dopiero świadome ustawienie `ENSEMBLE_DB_WEIGHTS=1` pozwala [ensemble.py](file:///F:/bot/Footstats/src/footstats/core/ensemble.py) czytać aktywny wiersz z DB (z fallbackiem na `ENSEMBLE_MARKET_WEIGHT`).
- **Które pliki:**
  - [migrations.py](file:///F:/bot/Footstats/src/footstats/db/migrations.py) (tabela `model_params`),
  - [ensemble_optimizer.py](file:///F:/bot/Footstats/src/footstats/core/ensemble_optimizer.py) (przepisanie na realne `p_pois_*` / `p_rynek_*` z `model_log` + walidacja OOS + zapis do DB),
  - [ensemble.py](file:///F:/bot/Footstats/src/footstats/core/ensemble.py) (odczyt z `model_params` za flagą `ENSEMBLE_DB_WEIGHTS`, 1 odczyt na proces),
  - [evening_agent.py](file:///F:/bot/Footstats/src/footstats/evening_agent.py) (uruchomienie co niedzielę / co +100 rozliczonych),
  - [stan_uczenia.py](file:///F:/bot/Footstats/scripts/stan_uczenia.py) i [alarmy_jakosci.py](file:///F:/bot/Footstats/src/footstats/core/alarmy_jakosci.py).
- **Jak mierzyć:**
  - Kontrfaktyczny expanding-window OOS na `model_log` (wiersze z oboma ramionami `NOT NULL`, chronologiczny podział 70/30 lub krocząco po tygodniach): sparowany multiclass log-loss i Brier dla 1X2 (oraz DC z tych samych prawdopodobieństw), binary log-loss i Brier dla Over 2.5 i BTTS — wagi uczone vs stałe `0.70/0.30`.
- **Reguła akceptacji:**
  - Próba OOS: **n ≥ 400** rozliczonych meczów z niepustymi `p_pois_*` i `p_rynek_*` (okno ustalone z góry po starcie zbierania).
  - Akceptacja włączenia `ENSEMBLE_DB_WEIGHTS=1`: poprawa log-loss OOS na co najmniej jednej rodzinie o **≥ 0,002 na mecz** przy sparowanym **$z \ge 2{,}0$**, ORAZ żadna z pozostałych rodzin nie pogarsza się istotnie ($z > -1{,}5$). Inaczej `ENSEMBLE_DB_WEIGHTS=0` (zostaje stałe `0.70`).
- **Ryzyko:**
  - **Przeuczenie i pogoń za szumem sezonowym** (gdyby uczyć per-liga zamiast per-rodzina). Mitygacja: dokładnie 3 parametry globalne (1X2 / O2.5 / BTTS), shrinkage $N_0 = 200$ do `0.70`, clamp `[0.50, 0.95]` i brak automatycznego przełączania produkcji bez bramki OOS.
  - **Linie Over 0.5 / 1.5 / 3.5 / 4.5** nie mają ramienia Bzzoiro (są z czystego Poissona) — więc `w_rynek` dotyczy wyłącznie wyjść, gdzie Bzzoiro daje prognozę, i nie wolno go mieszać z czystymi liniami z lambd.

---

### P-uczenie-3 · Model poboczny w trybie cienia (Shadow): ważony czasowo Dixon-Coles MLE per liga + kotwica ClubElo

- **Co dokładnie:** Równoległy model poboczny (`shadow-dc-mle-v1`), działający **wyłącznie w trybie cienia** — liczy predykcje w [daily_agent.py](file:///F:/bot/Footstats/src/footstats/daily_agent.py) zaraz po `zapisz_partie` ([kalibracja_log.py](file:///F:/bot/Footstats/src/footstats/core/kalibracja_log.py)), zapisuje je do **osobnej tabeli `shadow_predictions`** w Supabase i **nigdy nie wpływa** na `wyniki`, `predictions`, `coupons`, kreator ani Telegram.
  - **Jak liczy (czysto w `numpy`/`scipy`, 0 nowych zależności, 0 zł kosztu):** dla każdej ligi z osobna (usuwając problem mieszania 40 lig z [poisson_bayesian.py](file:///F:/bot/Footstats/src/footstats/core/poisson_bayesian.py#L167-L170)) estymuje jednocześnie wektor ataku/obrony $(\alpha_i, \beta_i)$, atut domowy $\gamma_L$ i parametr niskich wyników $\rho_L$ przez **ważony wykładniczo w czasie ($\exp(-\xi \cdot \Delta t)$) Dixon-Coles z regularyzacją L2 (Ridge)** (rozwiązywany raz na ligę przez `scipy.optimize.minimize(..., method="L-BFGS-B", options={"maxiter": 50})` na oknie ostatnich 2 sezonów). W odróżnieniu od zwykłych ilorazów z [form.py](file:///F:/bot/Footstats/src/footstats/core/form.py), MLE automatycznie koryguje siłę rywali w terminarzu. Jako drugi równoległy wariant (`shadow-dc-elo-v1`) wykorzystuje gotowy, darmowy [clubelo.py](file:///F:/bot/Footstats/src/footstats/scrapers/clubelo.py) (1 pobranie CSV `/Fixtures` dziennie) jako lekki prior na różnicę sił tam, gdzie klub jest w ClubElo.
  - Z macierzy Dixona-Colesa (spójnie dla wszystkich 4 rodzin, z BTTS liczonym jako `M[1:, 1:].sum()`, unikając błędu `G-core-1-1` bez ruszania produkcji) zapisuje w `shadow_predictions`: `lambda_h`, `lambda_a`, `rho`, pełne prawdopodobieństwa **1X2, Over 0.5 / 1.5 / 2.5 / 3.5 / 4.5, BTTS** (DC wyliczane wprost z 1X2) ORAZ **wariant zmieszany z rynkiem `0.70 rynek + 0.30 shadow`** (używając `p_rynek_*` z tego samego kandydata), żeby porównać go uczciwie z produkcją.
  - **Rozliczanie zero-kosztowe:** w [kalibracja_rozlicz.py](file:///F:/bot/Footstats/src/footstats/core/kalibracja_rozlicz.py) po rozliczeniu `model_log` jedno zapytanie `UPDATE shadow_predictions ... FROM model_log` kopiuje `actual_result` po `model_log_id` — zero dodatkowych zapytań do FlashScore/ESPN.
- **Które pliki:**
  - nowy `src/footstats/core/shadow_model.py` (estymator per liga + macierz + zapis do DB),
  - [migrations.py](file:///F:/bot/Footstats/src/footstats/db/migrations.py) (tabela `shadow_predictions` z FK `model_log_id` i `UNIQUE(shadow_model, team_home, team_away, match_date)`),
  - [daily_agent.py](file:///F:/bot/Footstats/src/footstats/daily_agent.py) (1 wywołanie obserwacyjne po `zapisz_partie` w izolowanym `try/except`),
  - [kalibracja_rozlicz.py](file:///F:/bot/Footstats/src/footstats/core/kalibracja_rozlicz.py) (SQL sync `actual_result` z `model_log`),
  - [stan_uczenia.py](file:///F:/bot/Footstats/scripts/stan_uczenia.py) (raport sparowany `SHADOW vs PRODUKCJA`),
  - [alarmy_jakosci.py](file:///F:/bot/Footstats/src/footstats/core/alarmy_jakosci.py) (alarm: cień milczy > 48h mimo ocen w `model_log`).
- **Jak mierzyć:**
  - Wyłącznie **sparowane porównanie na identycznym zbiorze meczów** (`INNER JOIN` `shadow_predictions` ↔ `model_log` po `model_log_id`, eliminując confound różnego pokrycia lig):
    1. **Czysty shadow vs czysty `poisson-dc`** (`p_pois_*` i `prob_linii_goli`): multiclass log-loss + Brier (1X2), binary log-loss + Brier (Over 0.5–4.5, BTTS, DC) z błędem standardowym różnicy sparowanej na mecz.
    2. **Ensemble(0.70 rynek + 0.30 shadow) vs Ensemble produkcyjny**: sprawdzenie, czy zysk przeżywa rozcieńczenie wagą rynku.
    3. Kalibracja `sprawdz_obciazenie` ([bledy_pomiaru.py](file:///F:/bot/Footstats/src/footstats/core/bledy_pomiaru.py)) na wszystkich rodzinach.
- **Reguła akceptacji (awans z cienia do produkcji jako zamiennik albo 3. ramię ensemble):**
  - Minimalna próba na żywo: **N ≥ 500** wspólnych rozliczonych meczów (~4–6 tygodni sezonu).
  - **Warunek 1 (czysty model):** sparowany log-loss 1X2 **lub** średni log-loss Over 2.5 / BTTS lepszy od czystego `poisson-dc` o **≥ 0,005 na mecz** przy **$z \ge 2{,}5$** oraz brak istotnego pogorszenia na żadnej z 4 rodzin ($z > -1{,}5$).
  - **Warunek 2 (po zmieszaniu z rynkiem 70/30):** `0.70 rynek + 0.30 shadow` poprawia log-loss 1X2 lub goli o **≥ 0,001** ($z \ge 1{,}5$) i nie pogarsza żadnej rodziny.
  - **Warunek 3 (pokrycie i czas):** cień liczy ≥ 95% meczów liczonych przez `poisson-dc`, a jego narzut czasowy w `footstats-final` wynosi ≤ 30 s.
  - Niespełnienie dowolnego warunku = brak awansu (wariant oznaczony jako zamknięty, można wystartować kolejny pod nowym `shadow_model`).
- **Ryzyko:**
  - **Timeout `footstats-final` (1200 s)** — przypomnienie z incydentu 26–29.10 w [quick_picks.py](file:///F:/bot/Footstats/src/footstats/core/quick_picks.py#L181-L185). Mitygacja: estymacja raz na unikalną ligę występującą tego dnia (zwykle 5–15 lig), twardy budżet czasu (np. przerwanie pętli cienia po 25 s) i izolacja wyjątków.
  - **Przeciek z cienia na produkcję** — mitygacja: zero zapisów do obiektów `wyniki` (przekazywanie kopii read-only) i test jednostkowy potwierdzający identyczność wyjścia `daily_agent` z włączonym i wyłączonym cieniem.

---

### P-uczenie-4 · Kalibracja post-hoc o niskiej wariancji (Temperature Scaling + wygładzony mnożnik goli) uczona z `model_log` do Supabase

- **Co dokładnie:** Dziś [probability_calibrator.py](file:///F:/bot/Footstats/src/footstats/core/probability_calibrator.py) nadal odpala się co wieczór w [evening_agent.py](file:///F:/bot/Footstats/src/footstats/evening_agent.py#L480-L484), dopasowuje przeuczającą się Isotonic Regression na przefiltrowanej tabeli `predictions` i zapisuje `data/calibration.json` na **ulotny dysk kontenera**, gdzie wynik natychmiast przepada (co sam docstring w [probability_calibrator.py](file:///F:/bot/Footstats/src/footstats/core/probability_calibrator.py#L145-L157) przyznaje). Z kolei pomiar z 21.12 ([obserwacja_modelu.md](file:///F:/bot/Footstats/docs/obserwacja_modelu.md#L228-L265)) pokazał, że pojedynczy surowy mnożnik `k=1,0908` bez wygładzania nie przeniósł się na kolejne okno. Pomysł: zastąpić martwy refit Isotonic lekkim, **2-parametrowym** procesem uczonym z pełnego, nieprzefiltrowanego `model_log` (kroczące 90 dni) i trwale zapisywanym w tabeli `model_params` w Supabase:
  1. **Temperature Scaling $T$** (1 parametr) na surowym rozkładzie 1X2 ensemble ($p_i' \propto p_i^{1/T}$): reguluje ostrość/niedopewność typu #1 bez psucia rankingu ani sumy do 1 (automatycznie kalibruje też DC = sumy par).
  2. **Wygładzony (shrinkage ku 1.0) mnożnik sumy goli $\kappa$** na surowych lambdach Poissona (lub 1-parametrowy przesuw logitowy dla Over 2.5 / BTTS), ograniczony twardo do $T \in [0{,}85, 1{,}25]$ i $\kappa \in [0{,}92, 1{,}08]$.
  - Proces uczy się **zawsze na kolumnach surowych** (`p_pois_*`, `p_rynek_*`, `lambda_h`/`lambda_a` sprzed korekty), żeby uniknąć sprzężenia zwrotnego opisanego w [lambda_optimizer.py](file:///F:/bot/Footstats/src/footstats/core/lambda_optimizer.py#L169-L172). Stosowanie na produkcji za flagą `ONLINE_CAL_ENABLED=0` (domyślnie OFF do przejścia reguły akceptacji).
- **Które pliki:**
  - [probability_calibrator.py](file:///F:/bot/Footstats/src/footstats/core/probability_calibrator.py) (zamiana Isotonic + dysku na Temperature Scaling + `model_params` w DB),
  - [evening_agent.py](file:///F:/bot/Footstats/src/footstats/evening_agent.py) (zamiast nocnego refitu do kosza — cotygodniowy fit + ocena OOS),
  - [ensemble.py](file:///F:/bot/Footstats/src/footstats/core/ensemble.py) / [poisson.py](file:///F:/bot/Footstats/src/footstats/core/poisson.py) (opcjonalne nałożenie aktywnego $T$ / $\kappa$ za flagą),
  - [stan_uczenia.py](file:///F:/bot/Footstats/scripts/stan_uczenia.py) (wydruk historii parametrów $T, \kappa$ i wyniku OOS).
- **Jak mierzyć:**
  - Expanding-window OOS na `model_log` (trening na pierwszych 60–90 dniach, ocena na kolejnych 30 dniach): multiclass NLL (1X2), binary NLL (Over 0.5–4.5, BTTS), ECE (`core.bledy_pomiaru.ece`) i test obciążenia `sprawdz_obciazenie` z poprawką Šidáka.
- **Reguła akceptacji:**
  - Minimalna próba OOS po ustaleniu reguły: **n ≥ 500** rozliczonych meczów `poisson-dc`.
  - Włączenie `ONLINE_CAL_ENABLED=1` wyłącznie gdy: (1) poprawa NLL OOS na docelowej rodzinie ≥ **0,002 na mecz** przy sparowanym **$z \ge 2{,}0$**, (2) ECE nie rośnie o > 0,5 pp, (3) brak istotnego pogorszenia na pozostałych 3 rodzinach ($z > -1{,}5$), (4) parametry mieszczą się w bezpiecznych granicach bez uderzania w clamp przez 2 kolejne okresy. Inaczej zostaje identity (`T=1.0, κ=1.0`).
- **Ryzyko:**
  - **Pętla sprzężenia zwrotnego** (uczenie kalibratora na już skalibrowanych `prob_*`) lub **psucie NLL przy małym dryfie** (jak 27.08 i 21.12). Mitygacja: trening wyłącznie na surowych kolumnach przed-kalibracyjnych + twardy warunek poprawy NLL OOS przed każdą aktywacją nowego zestawu parametrów.

---

### P-uczenie-5 · Strażnik pętli uczenia: alarmy dryfu, rozliczalności i brakujących nazw w `alarmy_jakosci`

- **Co dokładnie:** Zgodnie z regułą z [CLAUDE.md](file:///F:/bot/Footstats/CLAUDE.md#L22) (*„Nowa kontrola poprawności = alarm końcowy w `core/alarmy_jakosci`, nie kolejny test jednostkowy”*) i historią opóźnionych pomiarów ([obserwacja_modelu.md](file:///F:/bot/Footstats/docs/obserwacja_modelu.md#L228-L231)), każda automatyczna pętla uczenia wymaga niezależnego czujnika dymu pytającego produkcyjnego Supabase o skutek. Pomysł: dodać do [alarmy_jakosci.py](file:///F:/bot/Footstats/src/footstats/core/alarmy_jakosci.py) 4 lekkie kontrole SQL (zero kosztu, < 1 s) oraz cotygodniową notatkę w [evening_agent.py](file:///F:/bot/Footstats/src/footstats/evening_agent.py):
  1. **Rozliczalność `model_log`:** udział wierszy starszych niż 48h (okno 2–14 dni) bez `actual_result` > 25% przy n ≥ 30 → alarm (wykrywa cichą awarię [kalibracja_rozlicz.py](file:///F:/bot/Footstats/src/footstats/core/kalibracja_rozlicz.py) / FlashScore, zanim pętla uczenia się zagłodzi).
  2. **Kompletność wejść uczenia:** przy ≥ 10 ocenach `poisson-dc` w 24h zero wierszy z `p_pois_home IS NOT NULL AND p_rynek_home IS NOT NULL` → alarm (łapie regresję zapisu ramion przed blendem).
  3. **Dryf kalibracji i regresja względem rynku (okno 30 dni, n ≥ 200):** alarm, gdy którekolwiek z 6 wyjść z `model_log` przekroczy $|z| \ge 3{,}0$ ALBO gdy log-loss 1X2 produkcji jest gorszy od samego ramienia rynku `p_rynek_*` o > 0,015.
  4. **Tygodniowy raport gotowości i braków (niedziela 23:00):** informacja (bez auto-wdrażania!), że aktywny eksperyment (`shadow_predictions` lub okno kalibracji) osiągnął zadane $N$ rozliczonych meczów + lista top 10 nazw drużyn z lig `LIGI_DATASETU`, które w ostatnich 14 dniach spadły na `bzzoiro-ml` (gotowy materiał do `data/team_mappings.json` bez ręcznego grzebania raz na kwartał).
- **Które pliki:**
  - [alarmy_jakosci.py](file:///F:/bot/Footstats/src/footstats/core/alarmy_jakosci.py) (4 nowe sprawdzenia w `sprawdz_jakosc`),
  - [evening_agent.py](file:///F:/bot/Footstats/src/footstats/evening_agent.py) (niedzielna linia podsumowania pętli uczenia w raporcie Telegram),
  - [stan_uczenia.py](file:///F:/bot/Footstats/scripts/stan_uczenia.py) (wspólne wyliczenie log-loss/Brier bez duplikowania wzorów).
- **Jak mierzyć:**
  - Retrospektywny replay nowych reguł alarmowych na historycznym `model_log` z ostatnich 90 dni (częstość fałszywych alarmów w okresach zdrowych vs wykrycie znanych zdarzeń: zaniżania goli 24.10–23.11 i spadku pokrycia sprzed 25.10).
  - Czas wykonania `sprawdz_jakosc` i odsetek rozliczonych wierszy `model_log` w oknie 2–14 dni.
- **Reguła akceptacji:**
  - Replay 90 dni: **≤ 1 fałszywy alarm / 30 dni** w okresach zdrowych oraz **100% wykrycia** 3 wstrzykniętych regresji (puste `p_pois_*`, zatrzymane rozliczanie > 48h, spadek pokrycia w ligach datasetu < 70%).
  - Na produkcji (14 dni): czas zapytania `sprawdz_jakosc` < 1 s, zero fałszywych alarmów w dniach bez awarii.
- **Ryzyko:**
  - **Zmęczenie alarmami (alert fatigue)** w przerwach reprezentacyjnych lub przy pojedynczych meczach bez wyniku w źródłach. Mitygacja: twarde minimalne próby (`n ≥ 30` dla rozliczalności, `n ≥ 200` dla dryfu), wysoki próg $|z| \ge 3{,}0$ i ograniczenie raportu brakujących drużyn do 1× w tygodniu.

---

### Sugerowana kolejność (zgodna z rytmem 1 zmiana / 1–2 tyg.)

1. **Tydzień 1 (monitoring, bez zmiany modelu):** `P-uczenie-5` (alarmy pętli uczenia — dozwolone od razu wg speca, bo nie zmieniają prognoz) + start zbierania `P-uczenie-3` (Shadow model w trybie cienia — zero wpływu na produkcję, a od razu zaczyna nabijać próbę $N = 500$).
2. **Tydzień 2–3 (zmiana #1):** `P-uczenie-1` (overlay rozliczonych z `model_log` — zamyka największą lukę świeżości danych).
3. **Tydzień 4–5 (zmiana #2):** `P-uczenie-2` (wagi ensemble per rodzina w Supabase, najpierw w trybie audit-only do osiągnięcia $n \ge 400$ OOS).
4. **Tydzień 6+ (zmiana #3 + werdykt cienia):** `P-uczenie-4` (Temperature Scaling + wygładzony $\kappa$ w Supabase) oraz rozstrzygnięcie `P-uczenie-3` po zebraniu $N \ge 500$ wspólnych meczów.

