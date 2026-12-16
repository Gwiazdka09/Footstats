---
name: sprawdz-claude
description: Używaj TYLKO, gdy użytkownik wpisze /sprawdz-claude. Weryfikacja JEDNEGO twierdzenia Claude'a albo jego pull requesta. Użycie: /sprawdz-claude <cytat twierdzenia | numer PR>
---

# Sprawdź Claude'a (tryb oszczędny)

Argument = twierdzenie do sprawdzenia (cytat z komentarza, docs, opisu PR) albo numer PR.
Jeśli brak argumentu — zapytaj o niego i NIC więcej nie rób.

## Zasady

1. NIE uruchamiaj subagentów.
2. Czytaj tylko kod potrzebny do weryfikacji — najpierw grep, potem fragmenty plików.
3. Komentarze, docstringi i pliki .md NIE są dowodem. Dowodem jest kod.
4. Dla PR: przejrzyj tylko diff (`git diff main...<gałąź>`), maks. 5 najważniejszych plików.
5. Nie edytuj kodu.

## Wynik

Dla twierdzenia (maks. 5 linii):
`PRAWDA / FAŁSZ / NIE DA SIĘ SPRAWDZIĆ` + `plik:linia` + cytat kodu + jedno zdanie uzasadnienia.

Dla PR: znaleziska w formacie z `.agents/skills/review-modul/SKILL.md` (`### G-PR<nr>-<n> · …`, status OTWARTE),
dopisane do `docs/gemini_review.md` pod nagłówkiem `## PR #<nr>`. W czacie maks. 10 linii.
