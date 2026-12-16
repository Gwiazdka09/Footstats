"""
analyzer_helpers.py – Pomocnicze funkcje wydzielone z analyzer.py.
Etapy: wzbogacanie formy, sygnały, zapis backtest, cel kuponów,
analiza formy, parsowanie JSON, walidacja kuponów (czyste funkcje).
"""

import json
import logging
import math
import re
from datetime import datetime

logger = logging.getLogger(__name__)


# Mapowanie typ tipa → klucz prawdopodobieństwa w pred Poissona (wartości w %).
_TYP_DO_PROB_KEY: dict[str, str] = {
    "1": "p_wygrana",
    "x": "p_remis",
    "2": "p_przegrana",
    "btts": "btts",
}

# Podwójna szansa = SUMA dwóch wyników. Do 22.10 "1x" brało samo p_wygrana,
# a "x2" samo p_przegrana — zaniżone o remis (~25 pp); "12" nie istniało wcale.
_PODWOJNA_SZANSA: dict[str, tuple[str, str]] = {
    "1x": ("p_wygrana", "p_remis"),
    "x2": ("p_remis", "p_przegrana"),
    "12": ("p_wygrana", "p_przegrana"),
}

# Linia goli z typu: "over 2.5", "over2.5", "under 3,5". Bez liczby = 2.5
# (tak czytała to dotychczasowa reguła `startswith("over")`).
_LINIA_GOLI = re.compile(r"^(over|under)\s*(\d+(?:[.,]\d+)?)?")


def pewnosc_z_modelu(typ: str, pred: dict, fallback_pct: float | None = None) -> int:
    """
    FAZA 17.1/17.6: jedyne źródło pewności zapisywanej do predictions.
    Pewność = prawdopodobieństwo modelu (%) dla danego typu, NIE z EV.
    Deterministyczne dla (typ, pred) — ten sam mecz+tip daje tę samą pewność
    niezależnie od kupon_type (eliminuje niestabilność z 17.6).
    Fallback: LLM pewnosc_pct; ostatecznie 50.
    """
    p_mod = prob_modelu(typ, pred)
    if p_mod is not None:
        return int(round(max(1, min(99, p_mod))))
    return int(fallback_pct or 50)


def prob_modelu(typ: str, pred: dict) -> float | None:
    """Prawdopodobieństwo modelu (%) dla typu tipa. None jeśli brak danych."""
    if not pred:
        return None
    t = typ.strip().lower()
    # BTTS NIE przed mapa ogolna: model daje P(BTTS), wiec strona "nie" to dopelnienie.
    # Bez tego `pewnosc_z_modelu` spadalo do fallbacku 50 wlasnie dla typow, ktorych
    # model byl NAJPEWNIEJSZY (bt=20 → pewnosc strony NIE to 80, nie 50).
    if t in _BTTS_NO:
        bt = pred.get("btts")
        return None if bt is None else 100.0 - bt
    if t in _PODWOJNA_SZANSA:
        a, b = (pred.get(k) for k in _PODWOJNA_SZANSA[t])
        return None if a is None or b is None else a + b
    key = _TYP_DO_PROB_KEY.get(t)
    if key:
        return pred.get(key)
    linia = _LINIA_GOLI.match(t)
    if linia:
        # pred zna gotowe P tylko dla linii 2.5 (ensemble z Bzzoiro) — zostaje bez zmian.
        # Inna linia to INNY rynek: do 22.10 "Over 1.5" dostawało P(Over 2.5), od 22.10
        # None, a stąd stałe 50 w `predictions`. Teraz liczymy ją z λ ramienia Poissona
        # (ta sama macierz co predykcja); bez λ nadal None.
        nad = linia.group(1) == "over"
        if linia.group(2) in (None, "2.5", "2,5"):
            return pred.get("over25" if nad else "under25")
        return _prob_linii_z_lambd(float(linia.group(2).replace(",", ".")), nad, pred)
    return None


def _prob_linii_z_lambd(linia: float, over: bool, pred: dict) -> float | None:
    """P(Over/Under linia) w % z λ w `pred`; None gdy brak λ albo linia spoza 0.5-4.5."""
    lam_g, lam_a = pred.get("lambda_g"), pred.get("lambda_a")
    if lam_g is None or lam_a is None:
        return None
    from footstats.core.poisson import prob_linii_goli
    p_over = prob_linii_goli(float(lam_g), float(lam_a)).get(linia)
    if p_over is None:
        return None
    return 100.0 * p_over if over else 100.0 - 100.0 * p_over


def _wzbogac_forme(wyniki: list, top_n: int = 12) -> None:
    """
    Etap 4: Próbuje wzbogacić TOP N meczów o formę z SofaScore (Playwright).
    Modyfikuje wyniki in-place, dodając klucze sofa_forma_g/a i sofa_kontuzje_g/a.
    Bezpieczna — gdy Playwright niedostępny lub SofaScore błąd, po prostu pomija.
    """
    try:
        from footstats.scrapers.form_scraper import pobierz_forme_meczu, PLAYWRIGHT_OK
        if not PLAYWRIGHT_OK:
            logger.warning("[AI] Playwright niedostepny — CALY etap formy"
                           " SofaScore pominiety, mecze ida bez formy i kontuzji")
            return
    except ImportError as e:
        logger.warning("[AI] Brak form_scraper (%s) — CALY etap formy SofaScore"
                       " pominiety w tym przebiegu", e)
        return

    posortowane = sorted(
        range(min(len(wyniki), 20)),
        key=lambda i: (
            0 if wyniki[i].get("metoda") == "POISSON" else 1,
            -(wyniki[i].get("pred", {}) or {}).get("pewnosc", 0),
            -(max((v for _, v in wyniki[i].get("typy", [(None, 0)])), default=0)),
        ),
    )[:top_n]

    for idx in posortowane:
        w = wyniki[idx]
        g = w.get("gospodarz", "")
        a = w.get("goscie", "")
        if not g or not a:
            continue
        try:
            forma = pobierz_forme_meczu(g, a)
            fh = forma.get("home", {})
            fa_d = forma.get("away", {})

            if fh.get("form"):
                gs = fh.get("goals_scored", 0)
                gc = fh.get("goals_conceded", 0)
                wyniki[idx]["sofa_forma_g"] = f"{''.join(fh['form'])}({gs}:{gc})"
            if fa_d.get("form"):
                gs = fa_d.get("goals_scored", 0)
                gc = fa_d.get("goals_conceded", 0)
                wyniki[idx]["sofa_forma_a"] = f"{''.join(fa_d['form'])}({gs}:{gc})"

            inj_g = [i["name"] for i in fh.get("injuries", [])[:3]]
            inj_a = [i["name"] for i in fa_d.get("injuries", [])[:3]]
            if inj_g:
                wyniki[idx]["sofa_kontuzje_g"] = ", ".join(inj_g)
            if inj_a:
                wyniki[idx]["sofa_kontuzje_a"] = ", ".join(inj_a)
        except (KeyError, TypeError, ValueError, OSError) as e:
            logger.warning("[AI] Forma SofaScore dla meczu #%s nie do odczytania"
                           " (%s: %s) — mecz idzie bez formy i kontuzji",
                           idx, type(e).__name__, e)


def _sygnaly_summary(wyniki: list) -> str:
    """
    Etap 3: Buduje dynamiczne podsumowanie sygnałów dla Groq.
    Zwraca kilka linii kontekstu — co jest mocne, czego unikać w AKO.
    """
    n_pois = sum(1 for w in wyniki if w.get("metoda") == "POISSON")
    mocne: list[str] = []
    uwagi: list[str] = []

    _STRONG = {"HIGH_STAKES_TOP", "FINAL_TOP", "HIGH_STAKES_BOTTOM", "FINAL_RELEGATION"}

    for w in wyniki[:20]:
        g = w.get("gospodarz", "?")[:8]
        a = w.get("goscie", "?")[:8]
        pred = w.get("pred") or {}

        if w.get("metoda") != "POISSON":
            continue

        h2h_g      = pred.get("h2h_g",      {}) or {}
        heur_g     = pred.get("heur_g",     {}) or {}
        heur_a     = pred.get("heur_a",     {}) or {}
        fortress_g = pred.get("fortress_g", {}) or {}
        imp_g      = pred.get("imp_g",      {}) or {}
        cross      = (w.get("bzz_info") or {}).get("cross") or {}

        plus, minus = [], []
        if h2h_g.get("patent"):          plus.append("PATENT")
        if fortress_g.get("fortress"):   plus.append("TWIERDZA")
        if imp_g.get("status") in _STRONG: plus.append(imp_g["status"].replace("HIGH_STAKES_", ""))

        if heur_g.get("rotacja") or heur_a.get("rotacja"): minus.append("ROTACJA")
        if heur_g.get("zmeczenie") or heur_a.get("zmeczenie"): minus.append("ZMĘCZENIE")
        if cross.get("alert"): minus.append("ROZBIEŻNOŚĆ")

        label = f"{g}-{a}"
        if len(plus) >= 2:
            mocne.append(f"{label}({'+'.join(plus)})")
        if minus:
            uwagi.append(f"{label}({','.join(minus)})")

    linie = [f"PODZIAŁ: {n_pois} Poisson / {len(wyniki) - n_pois} ML"]
    if mocne:
        linie.append(f"MOCNE SYGNAŁY: {' | '.join(mocne[:5])}")
    if uwagi:
        linie.append(f"UNIKAJ W AKO:  {' | '.join(uwagi[:5])}")

    sofa_n = sum(1 for w in wyniki if w.get("sofa_forma_g"))
    if sofa_n:
        linie.append(f"FORMA SOFA: pobrana dla {sofa_n} meczów (patrz FORMA_SOFA i KONTUZJE w danych)")

    return "\n".join(linie)


def koryguj_tip_wg_modelu(tip: str, pw, pr, pp, prog_min: float = 33.0) -> "tuple[str, bool]":
    """D3 / Cel B bug 2 — guard selekcji Groq.

    Groq systematycznie wybierał wyjazdy/remisy (tip 2/X) przeciw faworytom-gospodarzom
    → 12.5% trafność tip=2. Gdy Groq wybrał wynik 1X2 którego model daje prob < prog_min
    → override na argmax modelu (najbardziej prawdopodobny 1X2). Tylko 1X2, brak prob → nie rusza.

    prog_min=33 (audyt 07-06, 104 settled): model argmax 60% vs Groq 48%; prog_min=15 był
    BEZUŻYTECZNY (48%=48%), prog_min=33 łapie pełny +12pp (plateau powyżej). Env-tunable
    przez GROQ_TIP_OVERRIDE_THRESHOLD. Zwraca (tip, czy_override).
    """
    if tip not in ("1", "X", "2"):
        return tip, False
    prob = {"1": pw, "X": pr, "2": pp}
    if any(prob[k] is None for k in prob):
        return tip, False  # brak prob modelu (np. mecz spoza coverage) → nie ruszaj
    if prob[tip] >= prog_min:
        return tip, False  # akceptowalna zgodność z modelem
    argmax = max(("1", "X", "2"), key=lambda k: prob[k])
    if argmax == tip:
        return tip, False
    logger.info("D3 guard: Groq tip=%s (prob modelu %.1f%% < %.0f) → override argmax=%s",
                tip, prob[tip], prog_min, argmax)
    return argmax, True


_OVER_TIPS = ("over 2.5", "over 2,5", "over")
_UNDER_TIPS = ("under 2.5", "under 2,5", "under")
_BTTS_YES = ("btts", "btts yes", "gg")
_BTTS_NO = ("btts no", "no btts", "btts nie", "nie btts", "ng")


def koryguj_tip_ou_btts(tip: str, o25, bt, prog_2way: float = 45.0) -> "tuple[str, bool]":
    """Guard selekcji Groq dla rynków 2-way (Over/Under, BTTS) — LLM tylko analizuje,
    model wybiera. Gdy model daje pickowi Groq prob < prog_2way → flip na stronę modelu.
    o25/bt = prob modelu 0-100 (P(Over), P(BTTS)). Brak prob → no-op.
    """
    t = (tip or "").strip().lower()
    if t in _OVER_TIPS:
        return ("Under 2.5", True) if (o25 is not None and o25 < prog_2way) else (tip, False)
    if t in _UNDER_TIPS:
        return ("Over 2.5", True) if (o25 is not None and (100 - o25) < prog_2way) else (tip, False)
    if t in _BTTS_YES:
        return ("BTTS NO", True) if (bt is not None and bt < prog_2way) else (tip, False)
    if t in _BTTS_NO:
        return ("BTTS", True) if (bt is not None and (100 - bt) < prog_2way) else (tip, False)
    return tip, False


# A1: ile typow moze powstac bez udzialu LLM-a. Ta sama pojemnosc co `top3`,
# zeby dzien awaryjny nie mial innej charakterystyki niz dzien normalny.
LIMIT_TYPOW_Z_MODELU = 3


def zbuduj_typy_z_modelu(wyniki: list, limit: int = LIMIT_TYPOW_Z_MODELU) -> list[dict]:
    """A1 — typy wylacznie z modelu, bez ani jednego slowa od LLM-a.

    Poisson/ensemble liczy prawdopodobienstwa i wybiera typ calkowicie bez Groqa,
    ale do 08.2026 przebieg zapisywal ZERO predykcji, gdy model jezykowy nie
    wypisal listy `top3`. Ta funkcja odcina te zaleznosc: liczby juz sa, trzeba
    je tylko przepisac do tej samej struktury, ktorej uzywa reszta potoku.

    Selekcja to `najlepszy_typ()` z paper-tradingu System — CELOWO nie nowy
    algorytm. Dzieki temu typ zapisany bez LLM-a jest tym samym typem, ktory
    system i tak by postawil, a nie trzecim wariantem selekcji do osobnego
    pomiaru. Dziedziczy tez jego filtry (prog `SELECTION_MIN_CONF`, kurs 1.2-4.0)
    i jego znana stronniczosc ku rynkom 2-way (patrz `tests/test_selekcja_
    stronniczosc_rynkow.py`) — awaryjna sciezka nie jest miejscem na jej naprawe.

    Zwraca nogi w formacie `top3` (mecz/typ/kurs/pewnosc_pct/ev_netto), oznaczone
    `_z_modelu`, posortowane od najpewniejszej. Pusta lista, gdy zaden mecz nie
    przechodzi filtrow — cisza jest wtedy poprawna odpowiedzia.
    """
    from footstats.core.kelly import ev_netto
    from footstats.core.system_paper import najlepszy_typ

    kandydaci = []
    for w in wyniki:
        best = najlepszy_typ(w)
        if best is None:
            continue
        prob, tip, kurs = best
        kandydaci.append((prob, tip, kurs, w))

    kandydaci.sort(key=lambda x: -x[0])

    legi: list[dict] = []
    for prob, tip, kurs, w in kandydaci[:limit]:
        # ev_netto w PROCENTACH — tak samo jak w schemacie odpowiedzi Groqa
        # (`"ev_netto": 6.8`). Ulamek rozjechalby wydruk i Telegram o dwa rzedy.
        ev_pct = round(ev_netto(prob / 100.0, kurs) * 100, 1)
        legi.append({
            "mecz":         f"{w.get('gospodarz', '')} vs {w.get('goscie', '')}",
            "typ":          tip,
            "kurs":         round(float(kurs), 2),
            "pewnosc_pct":  pewnosc_z_modelu(tip, w.get("pred") or {}, prob),
            "ev_netto":     ev_pct,
            "uzasadnienie": ("Typ wybrany przez model (Poisson/ensemble) —"
                             " warstwa opisowa LLM niedostepna."),
            "ryzyko":       [],
            "_z_modelu":    True,
        })
    return legi


_ROZDZIELACZ_MECZU = re.compile(r"\s+(?:vs\.?|-|\u2013|\u2014)\s+", re.IGNORECASE)


def _dopasuj_mecz(mecz_str: str, wyniki: list) -> dict:
    """Dopasowuje opis meczu z odpowiedzi modelu do wpisu w `wyniki`.

    Wymaga OBU druzyn (gospodarz ORAZ goscie). Dawne dopasowanie `g in ms or a in ms`
    zwracalo pierwszy trafiony, wiec "Inter" lapal "Internacional vs Gremio",
    a "Union Berlin" mylil sie z "Union SG".

    Kolejnosc: (1) rowna para znormalizowanych nazw; (2) obie nazwy jako
    podciagi opisu — przy wielu kandydatach wygrywa najdluzsza suma nazw.
    Brak dopasowania → {}.
    """
    from footstats.utils.normalize import normalize_team_name

    ms = (mecz_str or "").strip().lower()
    if not ms:
        return {}

    czesci = _ROZDZIELACZ_MECZU.split(ms, maxsplit=1)
    if len(czesci) == 2:
        mh, ma = normalize_team_name(czesci[0]), normalize_team_name(czesci[1])
        for w in wyniki:
            g = (w.get("gospodarz") or "").strip()
            a = (w.get("goscie") or "").strip()
            if g and a and normalize_team_name(g) == mh and normalize_team_name(a) == ma:
                return w

    najlepszy: dict = {}
    najdluzsza = 0
    for w in wyniki:
        g = (w.get("gospodarz") or "").strip().lower()
        a = (w.get("goscie") or "").strip().lower()
        if g and a and g in ms and a in ms and len(g) + len(a) > najdluzsza:
            najlepszy, najdluzsza = w, len(g) + len(a)
    if najlepszy:
        return najlepszy

    # (3) LLM bywa, ze skraca jedna nazwe ("Man Utd") — wtedy wystarczy jedna
    # druzyna, ale TYLKO gdy pasuje do dokladnie jednego meczu (inaczej kolizja).
    kandydaci = [
        w for w in wyniki
        if any(n and n in ms for n in (
            (w.get("gospodarz") or "").strip().lower(),
            (w.get("goscie") or "").strip().lower(),
        ))
    ]
    return kandydaci[0] if len(kandydaci) == 1 else {}


def _auto_zapisz_backtest(dane: dict, wyniki: list) -> None:
    """
    Zapisuje typy AI (top3 + kupony) do bazy backtest po każdej analizie.
    Bezpieczna — wyjątek nie blokuje głównej ścieżki.
    """
    try:
        from footstats.core.backtest import save_prediction
    except ImportError as e:
        # Analiza konczy sie sukcesem, a do bazy NIE trafia ani jeden typ.
        # Bez tego logu przebieg wyglada normalnie, a `predictions` zostaje puste.
        logger.error("[AI] Brak `save_prediction` (%s) — typy z TEJ analizy NIE"
                     " zostana zapisane do backtestu", e)
        return

    today = datetime.now().strftime("%Y-%m-%d")

    def _znajdz_mecz(mecz_str: str) -> dict:
        return _dopasuj_mecz(mecz_str, wyniki)

    _TYP_NORM = {"Over": "Over 2.5", "Under": "Under 2.5",
                 "OVER": "Over 2.5", "UNDER": "Under 2.5"}

    # DWIE liczby, bo opisuja dwa rozne stany. `zapisanych` = ile typow ma
    # pokrycie w bazie (nowe + juz istniejace) — na tym stoi detektor cichej
    # awarii, a ponowny przebieg tego samego dnia LEGALNIE nie tworzy nic nowego.
    # `nowych` = ile wierszy naprawde przybylo. Do 01.09 byla jedna liczba i log
    # mowil "Zapisano 4 predykcji" w przebiegu, po ktorym baza nie urosla.
    zapisanych = 0
    nowych = 0

    def _zapisz(typy: list, kupon_type: str) -> None:
        nonlocal zapisanych, nowych
        for t in typy:
            # A1: typ zbudowany bez LLM-a dostaje wlasna etykiete, zeby dalo sie
            # go odsiac w analizach (`by_kupon`) i zmierzyc osobno.
            # `prompt_version` mowi, ktory prompt wyprodukowal wiersz — przy
            # typie z modelu zaden prompt nie powstal i wpisanie "v5_json"
            # bylo by falszywym tropem przy analizie wersji promptow.
            etykieta = "model" if t.get("_z_modelu") else kupon_type
            wersja = "model_bez_llm" if t.get("_z_modelu") else "v5_json"
            mecz_str = t.get("mecz", "")
            w = _znajdz_mecz(mecz_str)
            czesci = mecz_str.split(" vs ", 1)
            home = w.get("gospodarz") or (czesci[0].strip() if czesci else mecz_str)
            away = w.get("goscie") or (czesci[1].strip() if len(czesci) > 1 else "")
            tip = _TYP_NORM.get(t.get("typ", ""), t.get("typ", ""))
            # FAZA 17.1/17.6: pewność z prob modelu (deterministyczna per mecz+tip).
            conf = pewnosc_z_modelu(t.get("typ", ""), w.get("pred") or {}, t.get("pewnosc_pct"))
            try:
                from footstats.ai.rag import wyciagnij_faktory
                faktory = wyciagnij_faktory(w.get("pred") or {})
            except (ImportError, KeyError, AttributeError) as e:
                # `factors` puste = RAG nie ma z czego sie uczyc, a w bazie
                # wyglada to identycznie jak "mecz bez czynnikow ryzyka".
                logger.warning("[AI] Nie moge wyciagnac faktorow (%s: %s) —"
                               " `factors` zostaje PUSTE dla tego typu",
                               type(e).__name__, e)
                faktory = []
            # D3: prob modelu 1X2 do zapisu. quick_picks daje pw/pr/pp top-level.
            # C2: override tipu NIE tutaj — robi go _nadpisz_tip_modelem na realnym
            # dane (gated GROQ_TIP_OVERRIDE) PRZED tym zapisem → backtest = live.
            pw = w.get("pw"); pr = w.get("pr"); pp = w.get("pp")
            try:
                _, utworzony = save_prediction(
                    match_date=w.get("data", today),
                    team_home=home,
                    team_away=away,
                    ai_tip=tip,
                    ai_confidence=conf,
                    league=w.get("liga", ""),
                    odds=t.get("kurs"),
                    kupon_type=etykieta,
                    prompt_version=wersja,
                    factors=faktory,
                    prob_home=pw, prob_draw=pr, prob_away=pp,
                    # Stempel modelu z quick_picks. Pusty tylko dla ścieżek,
                    # które go nie ustawiają — lepsze niż zgadywanie źródła.
                    model_source=w.get("model_source", ""),
                )
                zapisanych += 1
                nowych += utworzony
            except Exception as e:  # noqa: BLE001 — zapis nie moze zabic przebiegu
                # Cisza tutaj byla ostatnim miejscem, w ktorym dzien predykcji
                # mogl zniknac bez sladu. `predictions` to nie telemetria —
                # to jedyny zapis tego, co system wytypowal. Nie przerywamy
                # przebiegu (reszta nog ma sie zapisac), ale mowimy o tym glosno.
                logger.error("[AI] Nie udalo sie zapisac predykcji %s vs %s [%s]: %s",
                             home, away, tip, e)

    if dane.get("top3"):
        _zapisz(dane["top3"], "top3")
    for kkey in ("kupon_a", "kupon_b", "kupon_c", "kupon_d"):
        if (dane.get(kkey) or {}).get("zdarzenia"):
            _zapisz(dane[kkey]["zdarzenia"], kkey)

    # Ile wierszy NAPRAWDE wyladowalo w bazie. Detektor cichej awarii pytal
    # wczesniej o `dane["top3"]` PO weryfikacji kursow (KROK 4), a zapis dzieje
    # sie PRZED nia (KROK 3) — wiec dzien z zapisanymi predykcjami, ktorym
    # weryfikacja wycieta cały top3, byl zglaszany jako "ZERO predykcji".
    dane["_zapisanych"] = zapisanych
    dane["_nowych"] = nowych


def _buduj_cel_kuponow(cel_a: float | None, cel_b: float | None, stawka: float) -> str:
    """Generuje sekcję WYBÓR TYPU — zgodną z zakazem akumulatorów.

    Do 01.09 ta sekcja pochodziła z ery AKO i mówiła dosłownie „Zbuduj 2 kupony
    AKO", „Min 3 nogi, max 6 nóg", „nie buduj singla" oraz „pojedyncza noga tylko
    gdy kurs >= 1.80" — podczas gdy blok ZAKAZÓW dodany 31.08 żądał „One slip =
    EXACTLY 1 leg (single). No accumulators (AKO)". Prompt przeczył sam sobie.

    Model rozstrzygał to na korzyść surowszej reguły. Zmierzone na prawdziwych
    kandydatach: przy celach ustawionych odrzucał każdy mecz poniżej kursu 1.80
    („nie spełnia wymogu minimalnego kursu"), a w gałęzi produkcyjnej dostawał
    progi 63-86% na nogę przy zakazie mówiącym 50%. `kupon_a` zostawał pusty.

    Progi per noga nie mogą tu wracać: jedyny próg pewności nogi żyje
    w `KUPON_MIN_PEWNOSC_PCT` i jest wpisywany do bloku ZAKAZÓW. Dwie kopie
    tej samej reguły rozjeżdżają się po cichu — to była już trzecia.
    """
    # Zakaz powtarzania meczu NIE wraca tutaj: stoi już w ZAKAZACH jako
    # „Each kupon = a DIFFERENT match". Druga kopia tej samej reguły to
    # dokładnie mechanizm, który wywołał ten bug.
    baza = (
        "Każdy kupon = JEDEN mecz, JEDNA noga. Zero akumulatorów.\n"
        "Wybierz rynek o najwyższej pewności modelu, nie o najwyższym kursie.\n"
        "Kurs bierz z linii KURSY / KURSY RYNKÓW — nie wystawiaj typu bez kursu."
    )
    if cel_a is None and cel_b is None:
        return baza

    # Cel wygranej jest PREFERENCJĄ przy remisie, nie nadrzędnym kryterium:
    # singiel na rynku z pewnością >= progu nie osiągnie kursu 5x, więc
    # „wymagany kurs_laczny" byłby żądaniem niemożliwym — dokładnie tym,
    # które kasowało kupon. Prod (`daily_agent --faza final`) celów nie podaje.
    cele = [f"{etykieta}: preferuj wyższy kurs ~{cel:.0f} PLN wygranej netto"
            f" od stawki {stawka:.0f} PLN, ale NIGDY kosztem progu pewności."
            for etykieta, cel in (("KUPON A", cel_a), ("KUPON B", cel_b))
            if cel is not None]
    return baza + "\n" + "\n".join(cele)


def _analizuj_forme(mecze: list) -> dict:
    """Analyze last 5 matches: wins, losses, goals for/against, trend.

    Args:
        mecze: List of match dicts with keys: result (1/0/X), scored, conceded

    Returns:
        Dict with: wins, losses, draws, gf_avg, ga_avg, trend
    """
    if not mecze:
        return {
            "wins": 0, "losses": 0, "draws": 0,
            "gf_avg": 0.0, "ga_avg": 0.0,
            "trend": "unknown"
        }

    wins = sum(1 for m in mecze if m.get("result") == "1")
    losses = sum(1 for m in mecze if m.get("result") == "0")
    draws = sum(1 for m in mecze if m.get("result") == "X")

    gf_sum = sum(m.get("scored", 0) for m in mecze)
    ga_sum = sum(m.get("conceded", 0) for m in mecze)
    gf_avg = round(gf_sum / len(mecze), 2)
    ga_avg = round(ga_sum / len(mecze), 2)

    # Trend: compare first 2 matches vs last 2 matches
    if len(mecze) >= 2:
        early_wins = sum(1 for m in mecze[:2] if m.get("result") == "1")
        recent_wins = sum(1 for m in mecze[-2:] if m.get("result") == "1")
        if recent_wins > early_wins:
            trend = "strong_up" if recent_wins == 2 else "up"
        elif recent_wins < early_wins:
            trend = "strong_down" if recent_wins == 0 else "down"
        else:
            trend = "stable"
    else:
        trend = "unknown"

    return {
        "wins": wins,
        "losses": losses,
        "draws": draws,
        "gf_avg": gf_avg,
        "ga_avg": ga_avg,
        "trend": trend
    }


def _pierwszy_domkniety_obiekt(tekst: str) -> str | None:
    """Zwraca fragment od pierwszego `{` do miejsca, gdzie nawiasy się domykają.

    Po co: Groq (llama-3.1-8b) potrafi dokleic NADMIAROWY nawias zamykajacy —
    obiekt glowny domyka sie wtedy za wczesnie, a wszystko po nim to smiec.
    Zachlanne `\\{[\\s\\S]*\\}` bierze az do OSTATNIEGO nawiasu, wiec parsowanie
    pada i tracimy caly przebieg. Liczac glebokosc mozemy uciac dokladnie
    w punkcie domkniecia i odzyskac to, co model zdazyl poprawnie napisac.

    Swiadomie omija nawiasy wewnatrz stringow (i sekwencje ucieczki) — inaczej
    klamra w uzasadnieniu przesuwalaby licznik i ucinala w zlym miejscu.
    """
    start = tekst.find("{")
    if start < 0:
        return None
    glebokosc = 0
    w_stringu = False
    ucieczka = False
    for i in range(start, len(tekst)):
        znak = tekst[i]
        if ucieczka:
            ucieczka = False
            continue
        if znak == "\\":
            ucieczka = True
            continue
        if znak == '"':
            w_stringu = not w_stringu
            continue
        if w_stringu:
            continue
        if znak == "{":
            glebokosc += 1
        elif znak == "}":
            glebokosc -= 1
            if glebokosc == 0:
                return tekst[start:i + 1]
    return None


class OdpowiedzZeSzwem(str):
    """Odpowiedz modelu sklejona po kontynuacji (`partial + continuation`).

    To nadal zwykly `str` (kontrakt `_zapytaj_typera` bez zmian); `szew` niesie
    tylko pozycje sklejenia, zeby log nieudanego parsowania mogl pokazac otoczenie.
    """

    szew: int | None

    def __new__(cls, tekst: str, szew: int | None = None) -> "OdpowiedzZeSzwem":
        obiekt = super().__new__(cls, tekst)
        obiekt.szew = szew
        return obiekt


def _wyciagnij_json(tekst: str, szew: int | None = None) -> dict:
    """Wyciąga JSON z odpowiedzi AI (nawet jeśli AI doda tekst dookoła).

    `szew` — pozycja sklejenia po kontynuacji ucietej odpowiedzi (domyslnie
    brana z `OdpowiedzZeSzwem`); wylacznie do diagnostyki w logu bledu.

    Porazka tej funkcji kosztuje CALY dzienny przebieg: zaslepka nie ma klucza
    `top3`, wiec `ai_analiza_pewniaczki` pomija override tipu, pewnosc z modelu,
    bramki i zapis do `predictions` — a job i tak konczy sie exit=0. Dlatego
    najpierw probujemy naprawy, a nieodwracalna porazke logujemy jako ERROR.
    """
    tekst = tekst or ""  # content=None od modelu (ucieta odpowiedz) → pusty tekst
    match = re.search(r"\{[\s\S]*\}", tekst)
    if match:
        try:
            return json.loads(match.group())
        except json.JSONDecodeError:
            # CISZA CELOWA: to PIERWSZY krok lancucha naprawczego opisanego
            # w docstringu. Nieudana proba jest normalna — glosny jest WYNIK:
            # udana naprawa loguje WARNING nizej, nieodwracalna porazka ERROR.
            pass

    # Naprawa: utnij w miejscu, gdzie nawiasy sie domykaja (nadmiarowy nawias,
    # doklejony komentarz, urwana koncowka). Czesc odzyskana > nic.
    kandydat = _pierwszy_domkniety_obiekt(tekst)
    if kandydat:
        try:
            dane = json.loads(kandydat)
        except json.JSONDecodeError:
            # CISZA CELOWA, jak wyzej: drugi krok tego samego lancucha.
            dane = None
        if isinstance(dane, dict):
            logger.warning("[AI] JSON od modelu byl uszkodzony — naprawiony przez"
                        " domkniecie nawiasow (odzyskano %d kluczy: %s)",
                        len(dane), ", ".join(sorted(dane)[:6]))
            return dane

    try:
        return json.loads(tekst)
    except json.JSONDecodeError as e:
        # Sam poczatek nie rozstrzyga niczego: odpowiedz URWANA i odpowiedz
        # USZKODZONA wygladaja na pierwszych 200 znakach identycznie, a maja
        # przeciwne naprawy (budzet wyjscia vs prompt/parser). Bilans nawiasow
        # rozdziela je od razu — niezbilansowane znaczy urwanie. Koncowka jest
        # w logu, bo smiec siedzi zwykle wlasnie tam.
        # Pozycja bledu i otoczenie (repr → widac znaki niedrukowalne), a po
        # kontynuacji takze szew: tam najczesciej pekala sklejka.
        if szew is None:
            szew = getattr(tekst, "szew", None)
        diagnoza = " Blad: %s, pozycja bledu: %d, OKOLICA: %r." % (
            e.msg, e.pos, tekst[max(0, e.pos - 80):e.pos + 80])
        if szew is not None:
            diagnoza += " szew kontynuacji: %d, OKOLICA_SZWU: %r." % (
                szew, tekst[max(0, szew - 80):szew + 80])
        logger.error("[AI] Nie udalo sie sparsowac JSON z odpowiedzi modelu —"
                  " przebieg NIE zapisze zadnych predykcji. Dlugosc %d zn.,"
                  " nawiasy: otwarte %d / zamkniete %d (rozjazd = odpowiedz urwana)."
                  "%s POCZATEK: %s ||| KONIEC: %s",
                  len(tekst), tekst.count("{"), tekst.count("}"), diagnoza,
                  tekst[:250].replace("\n", " "), tekst[-250:].replace("\n", " "))
        return {"typ": "brak", "pewnosc": 0, "uzasadnienie": tekst[:300], "value_bet": False}


def _nadpisz_pewnosc_modelem(dane: dict, wyniki: list) -> None:
    """Cel B: nadpisz pewnosc_pct każdej nogi prawdopodobieństwem MODELU.

    Wywoływane PRZED _deduplikuj_kupony/_wymusz_40pct, żeby bramki 40%/75% oraz
    kotwice (>=75%) działały na prob modelu (pewnosc_z_modelu), nie na self-
    reported Groq pewnosc_pct. Regresja Cel B: Groq zawyżał pewność → słabe nogi
    przechodziły gate albo stawały się "kotwicą". Fallback: gdy brak pred modelu
    (mecz spoza coverage) → zostaje Groq pewnosc_pct (pewnosc_z_modelu sam robi
    fallback). In-place na dane (top3 + kupon_a..d).
    """
    def _pred_dla(mecz_str: str) -> dict:
        return _dopasuj_mecz(mecz_str, wyniki).get("pred") or {}

    def _enrich(legs: list) -> None:
        for z in legs:
            pred = _pred_dla(z.get("mecz", ""))
            z["pewnosc_pct"] = pewnosc_z_modelu(
                z.get("typ", ""), pred, z.get("pewnosc_pct")
            )

    if dane.get("top3"):
        _enrich(dane["top3"])
    for kkey in ("kupon_a", "kupon_b", "kupon_c", "kupon_d"):
        legs = (dane.get(kkey) or {}).get("zdarzenia")
        if legs:
            _enrich(legs)


def _nadpisz_tip_modelem(dane: dict, wyniki: list) -> None:
    """C2 / Cel B bug 2 — override REALNEGO tipu Groq argmaxem modelu.

    Gdy Groq wybrał wynik 1X2 którego model daje prob < 15% (skrajny rozjazd) →
    podmień na argmax modelu (koryguj_tip_wg_modelu, konserwatywny: tylko 1X2,
    brak prob → no-op). Wołane PRZED _nadpisz_pewnosc_modelem, żeby pewność i
    bramki 40%/75% liczyły się na FINALNYM tipie. In-place na dane (top3 +
    kupon_a..d). Gated flagą GROQ_TIP_OVERRIDE przez callera. Po włączeniu zapis
    backtest (_auto_zapisz_backtest) bierze ten sam tip → zgodność shadow↔live.
    """
    def _w_dla(mecz_str: str) -> dict:
        return _dopasuj_mecz(mecz_str, wyniki)

    from footstats.config import GROQ_TIP_OVERRIDE_THRESHOLD, GROQ_TIP_OVERRIDE_2WAY

    def _popraw(legs: list) -> None:
        for z in legs:
            w = _w_dla(z.get("mecz", ""))
            typ = z.get("typ", "")
            # 1X2 (3-way) — model argmax
            nowy, override = koryguj_tip_wg_modelu(
                typ, w.get("pw"), w.get("pr"), w.get("pp"),
                prog_min=GROQ_TIP_OVERRIDE_THRESHOLD,
            )
            if override:
                z["typ"] = nowy
                continue
            # Over/Under + BTTS (2-way) — model wybiera stronę
            nowy2, ov2 = koryguj_tip_ou_btts(
                typ, w.get("o25"), w.get("bt"), prog_2way=GROQ_TIP_OVERRIDE_2WAY,
            )
            if ov2:
                z["typ"] = nowy2

    if dane.get("top3"):
        _popraw(dane["top3"])
    for kkey in ("kupon_a", "kupon_b", "kupon_c", "kupon_d"):
        legs = (dane.get(kkey) or {}).get("zdarzenia")
        if legs:
            _popraw(legs)


def _deduplikuj_kupony(dane: dict, min_wspolna_pewnosc: int = 75) -> None:
    """
    Usuwa z kupon_b nogi współdzielone z kupon_a gdy pewnosc_pct < min_wspolna_pewnosc.
    Nogi o wysokiej pewności (kotwice >=75%) mogą być w obu kuponach — to legalna dywersyfikacja.
    Przelicza kurs_laczny i szansa_wygranej_pct kupon_b po przycinaniu.
    """
    a_zdarzenia = (dane.get("kupon_a") or {}).get("zdarzenia", [])
    b_zdarzenia = (dane.get("kupon_b") or {}).get("zdarzenia", [])
    if not a_zdarzenia or not b_zdarzenia:
        return

    # Klucz identyfikujący nogę: mecz + typ (lowercase, stripped)
    a_klucze_slabe = {
        (z.get("mecz", "").lower().strip(), z.get("typ", "").lower().strip())
        for z in a_zdarzenia
        if z.get("pewnosc_pct", 0) < min_wspolna_pewnosc
    }

    nowe_b = [
        z for z in b_zdarzenia
        if (z.get("mecz", "").lower().strip(), z.get("typ", "").lower().strip())
        not in a_klucze_slabe
    ]

    if len(nowe_b) == len(b_zdarzenia):
        return  # nic nie usunięto

    kupon_b = dane["kupon_b"]
    kupon_b["zdarzenia"] = nowe_b
    if nowe_b:
        kurs_l = math.prod(float(z.get("kurs", 1.0)) for z in nowe_b)
        szansa = math.prod(z.get("pewnosc_pct", 50) / 100.0 for z in nowe_b) * 100
    else:
        kurs_l, szansa = 1.0, 0.0
    kupon_b["kurs_laczny"] = round(kurs_l, 2)
    kupon_b["szansa_wygranej_pct"] = round(szansa, 1)
    kupon_b["_deduped"] = True


def _wymusz_40pct(dane: dict, min_szansa: float = 40.0) -> None:
    """
    Walidacja po stronie Python: jeśli kupon ma szansa_wygranej_pct < 40,
    usuwa nogi od najniższej pewności dopóki iloczyn >= 40% lub zostanie 1 noga.
    Aktualizuje kurs_laczny, szansa_wygranej_pct, wygrana_netto w miejscu.
    """
    for kupon_key in ("kupon_a", "kupon_b"):
        # `or {}`, nie `get(k, {})`: wartosc domyslna dziala tylko gdy klucza NIE MA,
        # a model jezykowy potrafi zwrocic klucz OBECNY z wartoscia `null`.
        # Zmierzone 31.08 — `.get` na None wywalalo caly przebieg.
        kupon = dane.get(kupon_key) or {}
        zdarzenia = kupon.get("zdarzenia") or []
        if not zdarzenia:
            continue

        def _szansa(legs):
            probs = [z.get("pewnosc_pct", 50) / 100.0 for z in legs]
            return math.prod(probs) * 100

        # Przycinaj od najsłabszej nogi dopóki szansa < min_szansa i len > 1
        while len(zdarzenia) > 1 and _szansa(zdarzenia) < min_szansa:
            # usuń nogę z najniższą pewnością
            zdarzenia.sort(key=lambda z: z.get("pewnosc_pct", 50))
            zdarzenia.pop(0)

        # Przelicz kurs i szansę
        kurs_l = 1.0
        for z in zdarzenia:
            kurs_l *= z.get("kurs", 1.0)

        szansa = _szansa(zdarzenia)
        kupon["zdarzenia"]           = zdarzenia
        kupon["kurs_laczny"]         = round(kurs_l, 2)
        kupon["szansa_wygranej_pct"] = round(szansa, 1)
        # wygrana_netto liczona ze stawki 10 PLN domyślnie (zaktualizuje się przy wyświetlaniu)
        kupon["_trimmed"] = True
