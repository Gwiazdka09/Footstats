---
name: review-modul
description: Używaj TYLKO, gdy użytkownik wpisze /review-modul. Oszczędny przegląd JEDNEGO modułu Footstats (błędy logiki, lookahead, ryzyka danych). Użycie: /review-modul <moduł>, np. /review-modul api albo /review-modul core-2
---

# Przegląd jednego modułu (tryb oszczędny)

Argument po komendzie = `<MODUŁ>`. Jeśli go brak — zapytaj o niego i NIC więcej nie rób.

## Zakres

Moduły zwykłe → folder `src/footstats/<MODUŁ>/`:
`db`, `ai`, `api`, `data`, `utils`, `scrapers`, `export`, `operator`.

`core` jest za duży na jedną rozmowę — tylko w trzech częściach (pliki z `src/footstats/core/`):

- **core-1 (model i prognoza):** poisson.py poisson_bayesian.py form.py h2h.py fatigue.py
  absencje.py lineup_strength.py importance.py fortress.py national_lambda.py
  lambda_optimizer.py ensemble.py ensemble_optimizer.py ml_features.py classifier.py
  calibration.py calibration_metrics.py probability_calibrator.py confidence.py
  availability_edge.py goals_value.py standings.py match_analysis.py opis_meczu.py
  wzorce_historyczne.py pattern_analyzer.py player_db.py
- **core-2 (rynki, kupony, rozliczanie):** coupon_settlement.py coupon_tracker.py
  bet_builder.py betbuilder_rules.py markets.py rynki.py rynki_dziennika.py
  ranking_rynkow.py value_bet.py kelly.py bankroll.py quick_picks.py weekly_picks.py
  match_tips.py system_coupons.py system_paper.py risk_proposals.py flip_advisor.py
  decision_score.py rozrzut_kursow.py odds_store.py clv_tracker.py clv_zalegle.py
  user_stats.py match_linker.py
- **core-3 (pipeline, pomiar, infrastruktura):** daily_phases.py daily_filters.py
  daily_io.py cloud_draft.py draft_health.py backtest.py walkforward.py wf_harness.py
  wf_db.py kalibracja_log.py kalibracja_rozlicz.py bledy_pomiaru.py testy_przewagi.py
  alarmy_jakosci.py apisports_gate.py circuit_breaker.py checkpoint.py response_cache.py
  async_utils.py czas_meczu.py data.py processing.py queue_analysis.py exceptions.py
  logging_config.py

Nie czytaj plików spoza zakresu, chyba że musisz sprawdzić jedną konkretną importowaną funkcję.

## Zasady oszczędzania (obowiązkowe)

1. NIE uruchamiaj subagentów. Pracuj sam, krok po kroku.
2. Najpierw wylistuj pliki zakresu z rozmiarami. Wybierz maksymalnie 8 najważniejszych
   (logika, obliczenia, zapis do bazy). Resztę wypisz jako „nieprzeczytane”.
3. Zanim przeczytasz cały plik — grep po interesujących miejscach, czytaj tylko fragmenty.
4. Nie czytaj testów, plików .md ani komentarzy jako źródła prawdy. Komentarze mogą kłamać — liczy się kod.
5. Nie uruchamiaj kodu ani testów. Nie edytuj kodu.
6. Nie czytaj i nie przeszukuj: `data/`, `assets/`, `logs/`, `docs/archive/`, `docs/roasts/`,
   `scripts/archive/`, `.claude/`, `.env*`, plików `*.db`, `*.parquet`, `*.csv`.

## Czego szukać (w tej kolejności)

1. Błędy logiczne: złe warunki, zła kolejność, dzielenie przez zero, off-by-one,
   pomylone jednostki/procenty, ciche łapanie wyjątków (`except: pass`).
2. Wyciek przyszłości (lookahead): użycie wyniku meczu lub danych spoza daty predykcji.
3. Ryzyka danych: zapis do produkcyjnej bazy, duplikaty, brak walidacji wejścia.
4. Twoje własne pomysły (maks. 3): spójrz z innej perspektywy niż główny programista (Claude).
   Ulepszenia, prostsze podejście, brakujące funkcje, lepsza architektura — z realnym zyskiem, nie styl.

Każde znalezisko MUSI mieć: `plik:linia`, cytat 1–3 linii kodu, dlaczego to błąd,
pewność (wysoka/średnia/niska). Bez cytatu = nie zgłaszaj.

## Wynik

DOPISZ (nie nadpisuj) do `docs/gemini_review.md` sekcję `## <MODUŁ>` z datą:
lista znalezisk + lista plików nieprzeczytanych.

Format jednego znaleziska (Claude go czyta i weryfikuje — trzymaj się dokładnie):

```
### G-<MODUŁ>-<nr> · <krótki tytuł>
- Status: OTWARTE
- Miejsce: plik.py:123
- Kod: `<cytat 1–3 linii>`
- Problem: <dlaczego to błąd>
- Pewność: wysoka/średnia/niska
```

Format pomysłu:

```
### P-<MODUŁ>-<nr> · <krótki tytuł>
- Status: NOWY
- Miejsce: plik.py:123 (albo „nowy moduł”)
- Pomysł: <co zmienić / dodać>
- Zysk: <co to da i jak to zmierzyć>
- Koszt/ryzyko: <mały/średni/duży + dlaczego>
```

Numeruj od 1 w obrębie modułu. Nie zmieniaj statusów cudzych wpisów.
Odpowiedź w czacie: maksymalnie 10 linii.
