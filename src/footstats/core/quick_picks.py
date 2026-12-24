import logging
import os
from collections import Counter
from datetime import datetime, timedelta
from rich.table import Table
from rich.panel import Panel
from rich import box
from footstats.utils.console import console
from footstats.config import PEWNIACZEK_PROG, USE_DIXON_COLES, W_BAYESIAN
from footstats.scrapers.bzzoiro import BzzoiroClient, _bzz_parse_prob
from footstats.core.ensemble import prob_z_kursow, ramie_rynku_z_kursow
from footstats.core.weekly_picks import _typy_pewne, _wynik_txt
# Cel proxowania w testach (mock.patch). Kalibracja per-wynik wyłączona po Cel B
# (patrz komentarz przy budowie pewnosci), import zostaje jako stabilny patch-target.
from footstats.core.probability_calibrator import calibrate_confidence  # noqa: F401

log = logging.getLogger(__name__)


def _cien_dc_mle(g: str, a: str, df_mecze) -> dict | None:
    """Ramie DC-MLE do dziennika. Awaria cienia nie moze ruszyc predykcji."""
    if df_mecze is None:
        return None
    try:
        from footstats.core.dc_mle import ramie_cienia
        return ramie_cienia(g, a, df_mecze)
    except (ImportError, KeyError, ValueError, TypeError, ArithmeticError) as e:
        log.warning("Cien DC-MLE pominiety dla %s-%s (%s: %s)", g, a, type(e).__name__, e)
        return None


def raport_pokrycia_poissona(blended: int, razem: int, powody: dict) -> None:
    """Jedna linijka na przebieg: ile meczow policzyl Poisson, ile fallback.

    PO CO: `cloud_draft._wykryj_model_source()` melduje "poisson-dc", bo sprawdza
    JEDYNIE, czy parquet sie laduje. Zmierzone 25.08 na `model_log`: Poisson
    policzyl 2 z 21 meczow (9%), 24.08 — 7 z 25, 20.08 — 11 z 49. Etykieta per
    mecz jest uczciwa, ale nikt jej nie czytal, a sam przebieg milczal.

    NIE alarmujemy per mecz. Pojedyncza para bez historii to stan normalny —
    komentarz przy `model_source` mowi o tym wprost — a log przy kazdej z nich
    bylby szumem, ktory niszczy alarmy tak samo skutecznie jak cisza. Liczy sie
    PROPORCJA i POWODY: inaczej nie odroznisz "brak historii dla 3 par" od
    "wyjatek w naszym kodzie wywala wszystko".
    """
    if razem <= 0 or blended >= razem:
        return
    # Brak powodow to NIE to samo co "brak historii" — to znaczy, ze fallback
    # zaszedl droga, ktorej nie zliczamy. Nie zgaduj w logu; powiedz, ze nie wiesz.
    opis = ", ".join(f"{nazwa}: {ile}" for nazwa, ile in
                     sorted(powody.items(), key=lambda kv: -kv[1])) or "NIEZNANE"
    log.warning(
        "Poisson policzyl %d z %d meczow (%d%%) — reszta poszla na fallback"
        " Bzzoiro-ML. Powody: %s",
        blended, razem, 100 * blended // razem, opis,
    )

#  MODUL 13d – SZYBKIE PEWNIACZKI (2 DNI) + SCOUT BOT  (v2.7.1)
# ================================================================
#
#  Dostepne PRZED zaladowaniem ligi (w glownym menu startowym).
#  Nie wymaga zadnych reqow poza Bzzoiro (juz zaladowanym na start).
#
#  Szybkie Pewniaczki 48h:
#    - Skanuje nadchodzace 48h z Bzzoiro ML
#    - Filtruje typy >= prog%
#    - Grupuje wg dni
#    - Pokazuje kursy bukmacherskie z Bzzoiro
#
#  Scout Bot – ocena ryzyka przed meczem:
#    - Dla kazdego pewniaczka: ocenia dodatkowe czynniki ryzyka
#    - Sprawdza spread kursow (niski kurs = mala wartosc)
#    - Liczy wartosc oczekiwana: EV = P * kurs - 1
#    - Ostrzega gdy ML sugeruje zbyt duza pewnosc (overconfidence)
#    - Ocenia: ZYSK (+) / NEUTRALNY (0) / STRATA (-) na dluga mete
#
#  Analiza kuponu:
#    - Ocenia wprowadzony kupon bukmacherski
#    - Sprawdza kazdy mecz przez Bzzoiro ML
#    - Wylicza EV kazdego zdarzenia i AKU
# ================================================================


def szybkie_pewniaczki_2dni(
    bzzoiro: "BzzoiroClient",
    prog: float = PEWNIACZEK_PROG,
    godziny: int = 48,
    df_mecze: object = None,
    cien: bool = True,
) -> list:
    """
    Skanuje nadchodzace mecze (domyslnie 48h) z Bzzoiro ML.

    Nie wymaga zaladowania zadnej ligi. Dziala wylacznie na danych ML.
    Kazdy mecz oceniany jest przez Scout Bot (EV, wartosc zakl., ryzyko).

    Parametry:
        bzzoiro  – klient BzzoiroClient
        prog     – minimalny prog pewnosci (domyslnie 75%)
        godziny  – horyzont czasowy w godzinach (domyslnie 48)
        cien     – licz DC-MLE do dziennika (nie wplywa na typy)

    Zwraca liste slownikow z pewniaczkami + ocena Scout Bota.
    """
    if not bzzoiro or not getattr(bzzoiro, "_valid", False):
        console.print("[yellow]Bzzoiro niedostepne – brak danych ML.[/yellow]")
        return []

    if df_mecze is None:
        try:
            from footstats.data.historical_loader import load_cached
            # Dolewka tylko na żywo: w testach i pomiarach historia ma być stała.
            swieze = os.getenv("DATASET_DOLEWKA", "1").strip() not in ("0", "false", "False")
            df_mecze = load_cached(swieze=True) if swieze else load_cached()
            # BUGFIX (06-26): load_cached zwraca schemat angielski (home/away/hg/ag/date),
            # który NIE przechodził waliduj_df_wyniki (oczekuje gospodarz/goscie/gole_g/gole_a/data)
            # → Poisson był CICHO pomijany, fallback na Bzzoiro-ML (nasz model nie działał live!).
            # Adapter renamuje schemat → Poisson rusza. DEFAULT ON (po de-risk 06-26: na meczach
            # reprezentacji identyczne typy bo brak historii klubowej; realna poprawa na ligach klubowych
            # = Poisson 51.8% offline zamiast Bzzoiro-ML). Escape-hatch: `QUICK_PICKS_USE_POISSON_CACHE=0`.
            _use_poisson = os.getenv("QUICK_PICKS_USE_POISSON_CACHE", "1").strip()
            if df_mecze is not None and _use_poisson not in ("0", "false", "False"):
                from footstats.core.wf_harness import adapt_to_prod_schema
                df_mecze = adapt_to_prod_schema(df_mecze)
        except (FileNotFoundError, ImportError, OSError, ValueError) as e:
            # To NIE jest odpadniecie pojedynczej pary — to wylaczenie Poissona
            # dla CALEGO przebiegu. Do 25.08 dzialo sie w ciszy, wiec brak
            # parquetu albo brak pyarrow wygladal identycznie jak zdrowy stan
            # (dokladnie ten przypadek opisuje komentarz przy `model_source`).
            log.warning("Dane historyczne niedostepne (%s: %s) — Poisson pominiety"
                        " dla calego przebiegu, zostaje Bzzoiro-ML",
                        type(e).__name__, e)
            df_mecze = None

    # Data-quality guard: waliduj df_mecze (kolumny/typy) przed użyciem w Poissonie.
    # Gdy niepoprawny → log + df_mecze=None (Poisson pominięty, zostaje Bzzoiro ML).
    if df_mecze is not None:
        try:
            from footstats.utils.logging import waliduj_df_wyniki
            if not waliduj_df_wyniki(df_mecze, "df_mecze (quick_picks)"):
                df_mecze = None
        except ImportError as e:
            # Uwaga na kierunek skutku: bez walidacji `df_mecze` NIE jest pomijany,
            # tylko idzie do Poissona NIESPRAWDZONY. Gorzej niz brak Poissona.
            log.warning("Walidator df_mecze niedostepny (%s) — dataset idzie do"
                        " Poissona BEZ sprawdzenia kolumn i typow", e)

    teraz    = datetime.now()
    granica  = teraz + timedelta(hours=godziny)

    console.print(f"[dim]🔍 Skanowanie Bzzoiro ML na {godziny}h...[/dim]")
    try:
        lista_ml = bzzoiro.predykcje_tygodnia()
    except (RuntimeError, OSError, ValueError) as e:
        console.print(f"[red]Bzzoiro blad: {e}[/red]")
        return []

    # 11.9 + A1(06-17): Inicjalizacja systemów λ przed pętlą.
    # fortress/h2h/heurystyka/klasyfikator budowane z df_mecze (historia).
    # ImportanceIndex POMINIĘTY — wymaga tabeli ligi (standings), niedostępnej
    # w ścieżce Bzzoiro. Patrz TODO A1 (źródło standings).
    fortress_sys = None
    h2h_sys = None
    heur_sys = None
    klas_sys = None
    if df_mecze is not None:
        try:
            from footstats.core.fortress import HomeFortress
            from footstats.core.h2h import AnalizaH2H
            from footstats.core.fatigue import HeurystaZmeczeniaRotacji
            from footstats.core.classifier import KlasyfikatorMeczu
            fortress_sys = HomeFortress(df_mecze)
            h2h_sys      = AnalizaH2H(df_mecze)
            heur_sys     = HeurystaZmeczeniaRotacji(df_mecze)
            klas_sys     = KlasyfikatorMeczu(df_mecze)
        except (ImportError, AttributeError, KeyError, ValueError) as e:
            # Awaria TUTAJ zeruje `factors` na KAZDEJ predykcji calego przebiegu
            # (te cztery systemy sa jedynym zrodlem tagow PATENT/ZEMSTA/TWIERDZA),
            # a puste `factors` sa nie do odroznienia od stanu normalnego — mecz
            # spoza naszej historii daje dokladnie to samo. Zmierzone 28.08:
            # 246 z 255 predykcji ma `factors='[]'`, wiec cichy blad schowalby sie
            # tu idealnie. `KeyError` w tuplu, bo systemy czytaja kolumny po
            # nazwie (`gospodarz`/`goscie`) i przy nieprzeadaptowanym schemacie
            # wysypuja sie wlasnie nim.
            log.warning("Systemy lambda (fortress/h2h/heurystyki) nie wstaly"
                        " (%s: %s) — `factors` beda puste w CALYM przebiegu",
                        type(e).__name__, e)

    console.print(f"[dim]   Pobrano {len(lista_ml)} wydarzen.[/dim]")

    # 29.10: od paginacji Bzzoiro (#60) lista ma ~600 wydarzen zamiast 50, a petla
    # nizej liczy Poissona dla KAZDEGO meczu w oknie. `footstats-final` przekroczyl
    # limit 1200 s cztery dni z rzedu (26-29.10, utkniety w KROKU 1) i nie zapisal
    # ani jednego typu. Ten sam filtr lig, ktory potok i tak stosuje pozniej
    # (`daily_agent`, `cloud_draft`, `system_paper`) — tylko PRZED kosztownym liczeniem.
    from footstats.config import LIGA_FILTER_ENABLED
    if LIGA_FILTER_ENABLED:
        from footstats.core.daily_filters import _pre_filtruj_ligi
        _n_przed_ligi = len(lista_ml)
        lista_ml = _pre_filtruj_ligi(lista_ml)
        console.print(f"[dim]   Filtr lig przed Poissonem: {_n_przed_ligi} -> "
                      f"{len(lista_ml)} wydarzen.[/dim]")

    wyniki = []
    # Pokrycie Poissona liczone PER PRZEBIEG. Bez tego jedyna informacja o tym,
    # ktory model realnie policzyl stawke, siedziala w `model_log` i nikt jej
    # nie czytal — 25.08 Poisson policzyl 2 z 21 meczow, a `/cron/draft` dalej
    # meldowal `model_source: poisson-dc`.
    _poisson_ok = 0
    _poisson_razem = 0
    _poisson_powody: Counter = Counter()
    for ev in lista_ml:
        g    = str(ev.get("gosp",  "") or "").strip()
        a    = str(ev.get("gosc",  "") or "").strip()
        liga = str(ev.get("liga",  "") or "?")
        d    = str(ev.get("data",  "") or "")[:10]
        godz = str(ev.get("godzina","") or "–")[:5]

        if not g or not a or not d:
            continue

        # Pomiń mecze już rozegrane lub w trakcie
        status = str(ev.get("status", "") or "").lower()
        if status and status not in ("notstarted", "scheduled", ""):
            continue

        # Filtruj tylko mecze w horyzoncie czasowym
        try:
            dm = datetime.strptime(
                f"{d} {godz}" if godz not in ("–","") else d,
                "%Y-%m-%d %H:%M" if godz not in ("–","") else "%Y-%m-%d"
            )
        except ValueError:
            try:
                dm = datetime.strptime(d, "%Y-%m-%d")
            except ValueError:
                # Kandydat WYPADA z puli. Cicho znaczylo: mecz nie istnieje.
                log.warning("Mecz %s-%s (%s) ma date %r nie do sparsowania —"
                            " wypada z puli kandydatow", g, a, liga, d)
                continue
        if not (teraz <= dm <= granica):
            continue

        pred_ml = ev.get("pred_ml")
        odds    = ev.get("odds") or {}

        # Źródło bez ramienia ML (fallback fixtures z API-Football) — prob policzy
        # sam Poisson niżej. Bez historii (df_mecze) nie ma z czego, więc pomijamy:
        # lepiej zero kuponów niż typ zgadywany.
        ma_ml = bool(pred_ml)
        if not ma_ml and df_mecze is None:
            continue

        if ma_ml:
            # Parsuj ML przez universalny parser (wszystkie formaty Bzzoiro)
            wyp = _bzz_parse_prob(pred_ml)
            if wyp is None:
                continue
            pw_raw, pr_raw, pp_raw, bt_raw, o25_raw = wyp
        else:
            pw_raw = pr_raw = pp_raw = bt_raw = o25_raw = 0.0

        # ── Cel B fix (06-20): NIE kalibruj per-wynik 1X2/bt/o25 ──
        # calibrate_confidence było zaprojektowane dla JEDNEJ liczby (confidence
        # wybranego typu vs tip_correct), nie dla rozkładu pw/pr/pp. Stosowane
        # per-wynik na zdegenerowanej krzywej (calibration.json n_train=41, stare
        # odwrócone predykcje, y∈[0.2857,0.35]) spłaszczało WSZYSTKIE wyniki do tej
        # samej wartości → po renorm UNIFORM 33.3/33.3/33.3 → sygnał ginął, System
        # paper-trading tworzył 0 kuponów (uniform < MIN_PROB=40). Root-cause Cel B.
        # Surowe prob Bzzoiro/Poisson niosą sygnał — używamy ich znormalizowanych
        # do 100% (parytet z offline walk-forward, który też NIE kalibruje).
        _s1x2 = pw_raw + pr_raw + pp_raw
        if _s1x2 > 0:
            pw  = round(pw_raw / _s1x2 * 100.0, 1)
            pr  = round(pr_raw / _s1x2 * 100.0, 1)
            pp  = round(pp_raw / _s1x2 * 100.0, 1)
        else:
            pw = pr = pp = round(100.0 / 3.0, 1)
        # bt/o25 z parsera moga byc None (Bzzoiro ich nie podalo). Do ensemble
        # idzie None (ramie Poissona nie jest rozcienczane zerem), a do pol
        # kandydata 0.0 = brak sygnalu (konwencja `quick_picks`).
        bt_ml, o25_ml = bt_raw, o25_raw
        bt  = round(bt_raw or 0.0, 1)
        o25 = round(o25_raw or 0.0, 1)
        # Brak rynku goli to brak typu na OBIE strony. Samo dopelnienie dawalo
        # Under 2.5 = 100% z braku danych.
        u25 = round(100.0 - o25, 1) if o25_raw is not None else 0.0

        # ── 11.4+11.9: Poisson ensemble z fortress/h2h — blend z Bzzoiro ──
        # A2 (06-17): wagi per-liga z ensemble_probs (domyślnie 70/30 Poisson/Bzzoiro,
        # Faza 16.4) zamiast sztywnego 50/50. Wagi są teraz realnie używane i strojone.
        poisson_blend = False
        _fort_g = None
        _h2h_g  = None
        _h2h_a  = None
        # P3/C: heurystyki trzymane w zewnętrznym scope — trafiają do `pred`, z którego
        # `rag.wyciagnij_faktory` czyta tagi (ROTACJA/ZMECZENIE). Wcześniej były lokalne
        # dla bloku try, więc RAG dostawał pusty pred → factors='[]' na każdej predykcji.
        _heur_g = None
        _heur_a = None
        # λ ramienia Poissona do `model_log` — patrz komentarz przy `lambda_poisson_h`.
        _lam_g = None
        _lam_a = None
        # Ramiona ensemble do `model_log`; None = ensemble nie wystartował / brak ramienia.
        _arm_pois = None
        _arm_rynek = None
        _w_rynek = None
        # Odmarzowione kursy — zawsze do `model_log` (obserwacja), do blendu tylko za flaga.
        _arm_kursy = prob_z_kursow(odds)
        _arm_dcmle = _cien_dc_mle(g, a, df_mecze) if cien else None
        if df_mecze is not None:
            try:
                from footstats.core.poisson import predict_match
                from footstats.core.ensemble import effective_market_weight, ensemble_probs
                _fort_g = fortress_sys.analiza(g) if fortress_sys else None
                _h2h_g  = h2h_sys.analiza(g, a)  if h2h_sys  else None
                _h2h_a  = h2h_sys.analiza(a, g)  if h2h_sys  else None
                # A1: zmęczenie/rotacja + typ meczu (stage=LIGA dla danych Bzzoiro)
                _heur_g = heur_sys.analiza(g, d) if heur_sys else None
                _heur_a = heur_sys.analiza(a, d) if heur_sys else None
                _klas = klas_sys.klasyfikuj(g, a, "REGULAR_SEASON", d) if klas_sys else None
                _pred_p = predict_match(
                    g, a, df_mecze,
                    heurystyka_g=_heur_g, heurystyka_a=_heur_a,
                    h2h_g=_h2h_g, h2h_a=_h2h_a,
                    fortress_g=_fort_g, klasyfikacja=_klas,
                )
                if not _pred_p:
                    # NAJCZESTSZY powod fallbacku i do 25.08 zupelnie niewidoczny:
                    # `predict_match` nic nie zwraca (brak historii pary w parquecie),
                    # BEZ wyjatku. Licznik wyjatkow tego nie widzial, wiec przebieg
                    # wygladal na czysty, choc 90% stawki liczyl fallback.
                    _poisson_powody["predict_match: brak wyniku"] += 1
                if _pred_p:
                    _lam_g = _pred_p.get("lambda_g")
                    _lam_a = _pred_p.get("lambda_a")
                    _p_pois = {"pw": _pred_p["p_wygrana"], "pr": _pred_p["p_remis"],
                               "pp": _pred_p["p_przegrana"], "bt": _pred_p["btts"],
                               "o25": _pred_p["over25"]}
                    # ── Cel C: ramie Dixon-Coles (flaga) — blend nad pw/pr/pp przed ensemble ──
                    # DC dotyka TYLKO 1X2; bt/o25 zostaja z classic. DC None -> _p_pois bez zmian.
                    if USE_DIXON_COLES:
                        from footstats.core.poisson_bayesian import blend_dixon_coles
                        _p_pois = blend_dixon_coles(_p_pois, g, a, df_mecze, w_bayesian=W_BAYESIAN)
                    # Oba ramiona + waga idą do `model_log` (kontrfaktyczny dobór
                    # ENSEMBLE_MARKET_WEIGHT po rozliczeniu). Kopie — nie mutujemy.
                    _arm_pois = dict(_p_pois)
                    if ma_ml:
                        _p_bzz  = {"pw": pw, "pr": pr, "pp": pp, "bt": bt_ml, "o25": o25_ml}
                        _arm_rynek = dict(_p_bzz)
                        if ramie_rynku_z_kursow() and _arm_kursy:
                            # Tylko rynki, ktore kursy wyceniaja; reszta zostaje z ML.
                            _p_bzz = {**_p_bzz, **{k: v for k, v in _arm_kursy.items()
                                                   if v is not None}}
                        _w_rynek = effective_market_weight(liga)
                        _fin = ensemble_probs(_p_pois, _p_bzz, liga=liga)
                    else:
                        # Brak ramienia ML (fallback fixtures) — czysty Poisson,
                        # NIE mieszaj z zerami z `_p_bzz`, bo rozcieńczyłyby sygnał.
                        _fin = _p_pois
                    pw  = round(_fin["pw"], 1)
                    pr  = round(_fin["pr"], 1)
                    pp  = round(_fin["pp"], 1)
                    bt  = round(_fin["bt"], 1)
                    o25 = round(_fin["o25"], 1)
                    u25 = round(100.0 - o25, 1)
                    poisson_blend = True
            except (ImportError, AttributeError, ValueError, KeyError, TypeError) as e:
                # Poisson niedostępny → zostaw Bzzoiro. Powód ZAPISUJEMY, bo bez
                # niego brak historii dla pary (stan normalny) wygląda identycznie
                # jak wyjątek w naszym kodzie. Log idzie zbiorczo po pętli —
                # per mecz byłby szumem przy kilkudziesięciu kandydatach.
                _poisson_powody[type(e).__name__] += 1

        _poisson_razem += 1
        if poisson_blend:
            _poisson_ok += 1

        # Źródło bez ML, w którym Poisson też nie dał rady → brak jakichkolwiek prob.
        if not ma_ml and not poisson_blend:
            continue

        # Zbierz typy pewne (na skalibrowanych prob)
        typy = _typy_pewne(pw, pr, pp, bt, o25, u25, g, a, prog)
        if not typy:
            continue

        # ── Scout Bot: ocena wartosci kazdego typu ──────────────────
        # Expected Value (EV) = P_skalibrowane * kurs - 1
        # EV > 0 = zysk na dluga mete, EV < 0 = strata
        scout = _scout_bot_ocen(typy, odds, pw, pr, pp, bt, o25, u25)

        # Oczekiwany wynik (most likely score ML). Źródło bez ML go nie ma → domyślny.
        ms = ((pred_ml or {}).get("most_likely_score") or {})
        # G-9: brak wyniku = None (nie zmyślone 1:0); 0 goli zostaje 0.
        wg = int(ms["home"]) if ms.get("home") is not None else None
        wa = int(ms["away"]) if ms.get("away") is not None else None

        wyniki.append({
            "data":       d,
            "godzina":    godz,
            "dt":         dm,           # datetime do sortowania
            "gospodarz":  g,
            "goscie":     a,
            "liga":       liga,
            "typy":       typy,
            "pw": pw, "pr": pr, "pp": pp,
            "bt": bt, "o25": o25,
            "pw_raw": pw_raw, "pr_raw": pr_raw, "pp_raw": pp_raw,
            "bt_raw": bt_raw, "o25_raw": o25_raw,
            # FIX Cel B #1: schemat oczekiwany przez warstwe AI (pewnosc_z_modelu/
            # wyciagnij_faktory) — bez tego confidence wraca do fallback Groq.
            "pred": {
                "p_wygrana":   pw,
                "p_remis":     pr,
                "p_przegrana": pp,
                "btts":        bt,
                "over25":      o25,
                "under25":     u25,
                # λ Poissona: z nich `prob_modelu` liczy linie goli ≠ 2.5
                # (Over 1.5/3.5…). None gdy mecz poszedł bez ramienia Poissona.
                "lambda_g":    _lam_g,
                "lambda_a":    _lam_a,
                # P3/C: sygnały λ, z których `rag.wyciagnij_faktory` robi tagi
                # (PATENT/ZEMSTA/TWIERDZA/ROTACJA/ZMECZENIE). Bez nich RAG zapisywał
                # factors='[]' i nie miał czego zestawiać z wynikami meczów.
                # imp_g/imp_a celowo puste — ImportanceIndex wymaga tabeli ligi,
                # niedostępnej w tej ścieżce (patrz komentarz przy inicjalizacji λ).
                "h2h_g":       _h2h_g,
                "h2h_a":       _h2h_a,
                "fortress_g":  _fort_g,
                "heur_g":      _heur_g,
                "heur_a":      _heur_a,
            },
            # P3/C: `rag.pobierz_rag_kontekst` przepuszcza wyłącznie "POISSON" —
            # bez tego pola kontekst RAG nigdy nie trafiał do promptu Groq.
            "metoda":     "POISSON" if poisson_blend else "ML",
            # Stempel modelu, ktory REALNIE policzyl ten wynik. Trafia do
            # `predictions.model_source` (backtest.save_prediction). Bez niego
            # nie da sie odroznic predykcji Poissona-DC od Bzzoiro-ML, a przez
            # brak pyarrow w obrazach prod (do 2026-08-07) wszystko, co jest
            # w bazie, pochodzi z fallbacku — mimo ze mierzone bylo jako "nasz
            # model". Per mecz, nie globalnie: Poisson potrafi odpasc na
            # pojedynczej parze bez historii, a reszta stawki liczy sie normalnie.
            "model_source": "poisson-dc" if poisson_blend else "bzzoiro-ml",
            # λ ramienia Poissona PRZED blendem DC i ensemble — do `model_log`,
            # ktory do 10.09 mial `lambda_h` puste w 1231 z 1231 wierszy. Osobny
            # klucz, NIE `lambda_h`: to pole `daily_phases` bierze za baze korekty
            # absencji, a λ jednego ramienia to inna liczba niz λ odtworzona
            # z koncowych prawdopodobienstw. Bzzoiro λ nie ma → None, nie zero.
            "lambda_poisson_h": _lam_g if poisson_blend else None,
            "lambda_poisson_a": _lam_a if poisson_blend else None,
            # Wejścia ensemble PRZED blendem (skala %, jak pw/pr/pp) + waga rynku.
            # arm_rynek/ensemble_w_rynek = None, gdy brak ramienia ML (czysty Poisson).
            "arm_poisson":      _arm_pois if poisson_blend else None,
            "arm_rynek":        _arm_rynek if poisson_blend else None,
            "ensemble_w_rynek": _w_rynek if poisson_blend else None,
            # `arm_rynek` to ZAWSZE ML Bzzoiro; kursy maja wlasny klucz, zeby po
            # przelaczeniu flagi kolumny `p_rynek_*` nie zmienily znaczenia.
            "arm_kursy":        _arm_kursy,
            "arm_dcmle":        _arm_dcmle,   # model w cieniu, tylko do `model_log`
            "wynik_g":    wg,
            "wynik_a":    wa,
            "odds":         odds,
            "scout":        scout,
            "poisson_blend": poisson_blend,
            "fortress_g":   _fort_g,
            "h2h_g":        _h2h_g,
        })

    # Sortuj: najpierw czasowo, potem najlepsza szansa malejaco
    raport_pokrycia_poissona(_poisson_ok, _poisson_razem, dict(_poisson_powody))

    wyniki.sort(key=lambda x: (x["dt"], -max(v for _, v in x["typy"])))
    return wyniki


def _scout_bot_ocen(
    typy: list,
    odds: dict,
    pw: float, pr: float, pp: float,
    bt: float, o25: float, u25: float,
) -> dict:
    """
    Scout Bot: ocenia wartosc kazdego typu przez pryzmat EV i spread.

    Logika:
      EV = P_model * kurs_bukmacher - 1.0
      EV > 0   → zysk w dlugim terminie (warto brac)
      EV 0.0   → neutralnie
      EV < 0   → strata strukturalna (bookmaker ma przewage)

    Oceny ryzyka:
      ✅ WARTOSC  – EV > +3% i ML >= 70%
      ⚡ SLABA    – EV 0-3% lub ML 60-70%
      ⚠️  UWAGA   – kurs < 1.3 (bookmaker zabezpiecza sie nisko)
      ❌ STRATA   – EV < 0 (bookmaker przecenia szanse)

    Parametry:
        typy  – lista (opis, szansa%) z _typy_pewne()
        odds  – dict kursow z Bzzoiro {home, draw, away, btts, over_2_5 ...}
        pw..u25 – prawdopodobienstwta z ML (%)

    Zwraca slownik: {oceny: [(opis, ev, ocena_str)], best_ev, ostrzezenia}
    """
    # Mapowanie typow na prawdopodobienstwta i klucze kursow
    P_MAP = {
        "1":        (pw,   "home"),
        "1X":       (pw + pr, None),
        "X2":       (pr + pp, None),
        "12":       (pw + pp, None),
        "2":        (pp,   "away"),
        "X":        (pr,   "draw"),
        "BTTS":     (bt,   "btts"),
        "Over 2.5": (o25,  "over_2_5"),
        "Under 2.5":(u25,  "under_2_5"),
    }

    oceny = []
    all_ev = []
    ostrzezenia = []

    for typ_opis, szansa in typy:
        # Dopasuj typ do P_MAP
        p_val = szansa / 100.0   # juz jako ulamek
        kurs  = None
        # Dopasowanie po KODZIE typu (np. "1X – ...", "BTTS TAK"), nie po
        # podciagu: "1" lapalo "1X"/"12", a "2" lapalo "Over 2.5".
        kod = typ_opis.split(" – ")[0].strip()
        if kod not in P_MAP:
            kod = next((k for k in ("BTTS", "Over 2.5", "Under 2.5")
                        if kod.upper().startswith(k.upper())), kod)
        odds_key = P_MAP[kod][1] if kod in P_MAP else None
        if odds_key and isinstance(odds, dict):
            k = odds.get(odds_key)
            if k:
                try:
                    kurs = float(str(k).replace(",", "."))
                except (ValueError, TypeError):
                    log.warning("Kurs %r (%s) nie do odczytania — EV dla"
                                " tego typu NIE zostanie policzone", k, odds_key)
                    kurs = None

        if kurs and kurs > 1.0:
            ev = round(p_val * kurs - 1.0, 3)
        else:
            ev = None

        # Okresl ocene
        if ev is None:
            # Brak kursu – tylko ocena ML
            if szansa >= 82:
                ocena = "✅ ML WYSOKI"
            elif szansa >= 72:
                ocena = "⚡ ML SREDNI"
            else:
                ocena = "⚠️  ML GRANICZNY"
        elif ev > 0.05:
            ocena = "✅ WARTOSC+"     # EV > 5%: wyraznie na plus
        elif ev > 0.01:
            ocena = "⚡ LEKKO+"      # EV 1-5%: slaba wartosc
        elif ev >= -0.01:
            ocena = "➖ NEUTRALNY"   # EV ~0: wash
        elif kurs and kurs < 1.35:
            ocena = "⚠️  NISKI KURS" # Kursy ponizej 1.35 sa ryzykowne w AKU
        else:
            ocena = "❌ EV UJEMNY"   # EV < -1%: strata

        if kurs and kurs < 1.3:
            ostrzezenia.append(
                f"Kurs {kurs} jest bardzo niski – 1 strata kasuje wiele zyskow w AKU"
            )
        if szansa >= 90:
            ostrzezenia.append(
                f"{typ_opis[:20]}: ML {szansa:.0f}% – overconfidence, sprawdz w innym zrodle"
            )

        oceny.append({
            "typ":   typ_opis,
            "ev":    ev,
            "kurs":  kurs,
            "ocena": ocena,
        })
        if ev is not None:
            all_ev.append(ev)

    best_ev = max(all_ev) if all_ev else None

    return {
        "oceny":        oceny,
        "best_ev":      best_ev,
        "ostrzezenia":  list(set(ostrzezenia)),   # deduplikacja
    }


def wyswietl_szybkie_pewniaczki(
    wyniki: list,
    prog: float = PEWNIACZEK_PROG,
    godziny: int = 48,
):
    """
    Wyswietla Szybkie Pewniaczki 48h z ocena Scout Bota.

    Grupuje mecze wg dni.
    Dla kazdego pewniaczka pokazuje:
      - Typy z szansa
      - Kursy bukmacherskie
      - EV (Expected Value) z ocena
      - Ostrzezenia Scout Bota
    """
    if not wyniki:
        console.print(Panel(
            f"[yellow]Brak pewniakow >= {prog:.0f}% w nastepnych {godziny}h.[/yellow]\n"
            "[dim]Sprobuj obnizyc prog lub sprawdz za kilka godzin.[/dim]",
            border_style="yellow", title="Szybkie Pewniaczki"
        ))
        return

    teraz = datetime.now()
    granica_dt = teraz + timedelta(hours=godziny)

    # Naglowek
    console.print(Panel(
        f"[bold yellow]⚡ SZYBKIE PEWNIACZKI  "
        f"[white]{len(wyniki)} meczow >= {prog:.0f}%[/white] ⚡[/bold yellow]\n"
        f"[dim]Teraz: {teraz.strftime('%d.%m %H:%M')} → "
        f"{granica_dt.strftime('%d.%m %H:%M')}  "
        f"| Tylko ML Bzzoiro | Scout Bot EV aktywny[/dim]",
        border_style="yellow",
        title="[bold yellow]⚡ SZYBKIE PEWNIACZKI 48h – FootStats[/bold yellow]",
        padding=(0, 2),
    ))
    console.print()

    # Grupuj wg daty
    dni: dict = {}
    for p in wyniki:
        d = p["data"]
        dni.setdefault(d, []).append(p)

    for dzien, mecze in sorted(dni.items()):
        try:
            dzien_str = datetime.strptime(dzien, "%Y-%m-%d").strftime("%A, %d.%m.%Y")
        except ValueError:
            # CISZA CELOWA: to formatowanie NAGLOWKA do konsoli. Fallback pokazuje
            # surowa date, wiec uzytkownik i tak widzi, ze cos jest nietypowe —
            # informacja nie ginie, a log dublowalby to, co juz jest na ekranie.
            dzien_str = dzien
        console.print(f"\n[bold cyan]── {dzien_str} ──[/bold cyan]")

        for p in mecze:
            g, a = p["gospodarz"], p["goscie"]
            kol  = "green" if p.get("scout", {}).get("best_ev", -1) and p["scout"]["best_ev"] > 0.03 else "white"

            console.print(
                f"  [bold {kol}]{g} vs {a}[/bold {kol}]  "
                f"[dim]{p['godzina']}  {p['liga']}[/dim]  "
                f"[dim yellow]Typ: {_wynik_txt(p['wynik_g'], p['wynik_a'])}[/dim yellow]"
            )
            console.print(
                f"  [dim]ML:  1={p['pw']:.0f}%  X={p['pr']:.0f}%  2={p['pp']:.0f}%  "
                f"BTTS={p['bt']:.0f}%  Over2.5={p['o25']:.0f}%[/dim]"
            )

            # Kursy z Bzzoiro
            odds = p.get("odds", {}) or {}
            if isinstance(odds, dict) and any(odds.values()):
                o1 = odds.get("home", "–"); ox = odds.get("draw", "–"); o2 = odds.get("away", "–")
                console.print(f"  [dim]Kursy: 1={o1}  X={ox}  2={o2}[/dim]")

            # Typy pewne + ocena Scout Bota
            scout = p.get("scout", {})
            oceny_idx = {oc["typ"]: oc for oc in scout.get("oceny", [])}

            t_s = Table(box=box.SIMPLE, show_header=False, pad_edge=False, padding=(0, 1))
            t_s.add_column("Typ",   style="white",        width=28)
            t_s.add_column("Sz.",   style="bold yellow",  width=7,  justify="right")
            t_s.add_column("Kurs",  style="dim cyan",     width=6,  justify="right")
            t_s.add_column("EV",    style="dim",          width=8,  justify="right")
            t_s.add_column("Ocena", style="bold",         width=18)

            for tn, tv in p["typy"]:
                oc    = oceny_idx.get(tn, {})
                kurs  = f"{oc.get('kurs','–')}" if oc.get("kurs") else "–"
                ev    = f"{oc.get('ev',0)*100:+.1f}%" if oc.get("ev") is not None else "–"
                ocena = oc.get("ocena", "")
                # Kolor oceny
                if "WARTOSC" in ocena:  kol_o = "bold green"
                elif "LEKKO"  in ocena: kol_o = "green"
                elif "STRATA" in ocena or "UJEMNY" in ocena: kol_o = "red"
                elif "UWAGA"  in ocena or "NISKI"  in ocena: kol_o = "yellow"
                else:                   kol_o = "dim"
                t_s.add_row(tn, f"{tv:.1f}%", kurs, ev, f"[{kol_o}]{ocena}[/{kol_o}]")

            console.print(t_s)

            # Ostrzezenia Scout Bota
            for ost in scout.get("ostrzezenia", []):
                console.print(f"  [yellow]⚠️  Scout: {ost}[/yellow]")

            console.print()

    # Legenda EV
    console.print(
        "[dim]EV = Expected Value: % zysku/straty na dluga mete per 1 PLN postawiony\n"
        "✅ WARTOSC+ = EV>5%  ⚡ LEKKO+ = EV 1-5%  ➖ = neutralnie  "
        "❌ = strata strukturalna  ⚠️ = niski kurs < 1.35[/dim]\n"
    )


# ================================================================
#  MODUL 18 - GLOWNA PETLA
