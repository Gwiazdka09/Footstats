# G-9 — brak wyniku Bzzoiro → None zamiast zmyślonego wyniku

## Reguła akceptacji (zapisana przed zmianą kodu)

Zmiana G-9 (brak wyniku Bzzoiro → None zamiast zmyślonego 1-1/1-0; 0 goli zostaje 0). Typ: naprawa błędu danych w sygnale `roznica_modeli`, bez wpływu na prawdopodobieństwa modelu. Akceptacja: (1) testy: brakujący wynik nie daje roznica_modeli, zero goli nie staje się 1; (2) 14 dni prod: liczba wierszy z roznica_modeli liczoną z wyniku zmyślonego = 0 (log zbiorczy); NLL 1X2 i O/U 2.5 w model_log z tych 14 dni nie gorsze niż w 14 dniach przed zmianą o więcej niż 0,005 nata. Revert, gdy (2) nie spełnione. Pomiar wagi rynku (ramiona w model_log, start 17.12) nie jest zaburzony — G-9 nie dotyka prawdopodobieństw ramion.
