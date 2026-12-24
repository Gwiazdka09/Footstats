import logging
import time
import requests
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from footstats.utils.cache import _cache_get, _cache_set
from footstats.config import PEWNIACZEK_DNI, BZZOIRO_MAX_ROZN
# Re-eksport wsteczny: daily_agent importuje ENV_BZZOIRO z tego modułu.
from footstats.config import ENV_BZZOIRO  # noqa: F401

logger = logging.getLogger(__name__)

# Paginacja /predictions/ (2026-10-25): API zwraca `count: 609`, ale `results`
# ma tylko 50, a `next` jest None — `page`/`page_size` sa ignorowane, dziala
# wylacznie `limit` + `offset`. Bez tego gubilismy ~92% tygodnia, w tym dzisiejsze
# wieczorne mecze (np. Barcelona - Real, 20:00).
_BZZ_LIMIT_STRONY = 200
_BZZ_MAX_STRON = 20

# API v1 wycofane 04.12.2026 (HTTP 410) — od tego dnia potok nie dostawal ani
# jednego meczu przy exit 0. v2 trzyma prawdopodobienstwa pod `markets.*`,
# a kursy NIE sa juz czescia obiektu meczu: bierzemy je hurtem z /odds/
# (konsensus), jedna paginacja na rynek zamiast zapytania na kazdy mecz.
# Rynek v2 -> {outcome: klucz w naszym slowniku `odds`}.
_BZZ_RYNKI_KURSOW = {
    "1x2":           {"HOME": "home", "DRAW": "draw", "AWAY": "away"},
    "over_under_25": {"over": "over_2_5", "under": "under_2_5"},
    "btts":          {"yes": "btts"},
}
_BZZ_WATKI_KURSOW = 3   # rynki rownolegle: 24.12 pomiar 6,8 s zamiast ok. 20 s
_BZZ_MAX_STRON_KURSOW = 40   # ~2800 wierszy 1X2 na 17.12.2026 = 14 stron

# ================================================================
#  MODUL 4c – BZZOIRO (sports.bzzoiro.com) v2.7
#  DARMOWY bez limitu: ML predictions CatBoost + kursy bukmacherskie
# ================================================================

class BzzoiroClient:
    """
    Klient sports.bzzoiro.com.
    BEZ LIMITU zapytan. ML CatBoost predictions + odsy bukmacherskie.
    Uzywa do cross-walidacji i wzbogacenia predykcji FootStats.
    Header: Authorization: Token KEY
    """
    BASE = "https://sports.bzzoiro.com/api/v2"

    # Mapowanie kodow lig Bzzoiro do ID
    _LIGA_IDS = {
        "PL":  1,  "PPL": 2,   "PD":  3,   "SA":  4,   "BL1": 5,
        "FL1": 6,  "CL":  7,   "ELC": 12,  "DED": 10,  "BSA": 9,
        "EKS": None,  # nie ma Ekstraklasy w Bzzoiro
    }

    def __init__(self, api_key: str):
        self.headers = {"Authorization": f"Token {api_key}"}
        self._valid: bool | None = None

    def waliduj(self) -> tuple[bool, str]:
        """Sprawdza poprawnosc klucza. Retry z backoffem na timeout/blad sieci."""
        last_err = ""
        for attempt in range(3):
            try:
                r = requests.get(f"{self.BASE}/leagues/",
                                 headers=self.headers, timeout=15)
                if r.status_code == 200:
                    self._valid = True
                    dane = r.json()
                    n = dane.get("count") or len(dane.get("results", []))
                    return True, f"OK – {n} lig dostepnych"
                elif r.status_code == 401:
                    self._valid = False
                    return False, "Nieprawidlowy klucz Bzzoiro (401)"
                elif 400 <= r.status_code < 500 and r.status_code != 429:
                    # 4xx nie naprawi sie po retry. Powod od API idzie dalej do
                    # alertu: 04.12 "410" bez "v1 retired, use v2" dalo 13 dni ciszy.
                    self._valid = False
                    return False, f"HTTP {r.status_code}: {_powod_api(r)}"
                else:
                    last_err = f"HTTP {r.status_code}"
            except (requests.RequestException, ConnectionError) as e:
                last_err = str(e)

            if attempt < 2:
                delay = 2 ** attempt
                logger.warning(f"Bzzoiro waliduj() blad ({last_err}), retry {attempt+1}/3 za {delay}s")
                time.sleep(delay)

        self._valid = False
        return False, last_err

    def _get(self, path: str, params: dict | None = None) -> dict | None:
        """GET na sciezke API albo na pelny URL (link `next` z paginacji v2)."""
        cache_key = f"bz:{path}:{params}"
        url = path if path.startswith("https://") else f"{self.BASE}{path}"
        cached = _cache_get(cache_key)
        if cached is not None:
            return cached
        for attempt in range(3):
            try:
                r = requests.get(url, headers=self.headers, params=params, timeout=15)
                if r.status_code == 200:
                    data = r.json()
                    _cache_set(cache_key, data)
                    return data
                if r.status_code in (429, 500, 502, 503, 504):
                    if attempt < 2:
                        delay = 2 ** attempt
                        logger.warning(f"Bzzoiro HTTP {r.status_code} na {path}, retry {attempt+1}/3 za {delay}s")
                        time.sleep(delay)
                    else:
                        logger.error(f"Bzzoiro HTTP {r.status_code} na {path}, ostatnia próba")
                    continue
                logger.error(f"Bzzoiro HTTP {r.status_code} na {path}")
                return None
            except (requests.RequestException, ConnectionError) as e:
                delay = 2 ** attempt
                logger.error(f"Bzzoiro request error na {path} (próba {attempt+1}/3): {e}")
                if attempt < 2:
                    time.sleep(delay)
        return None

    # predykcja_meczu() usunieta 2026-07-30. Od dawna byla samym nagrobkiem —
    # rzucala RuntimeError, bo API Bzzoiro oddawalo ten sam wynik dla roznych
    # event_id (bug cache po ich stronie). Zero wolan w kodzie.
    # Zamiennik: predykcje_tygodnia() ponizej.

    def _pobierz_strony_predykcji(self, params: dict) -> list:
        """Zbiera wszystkie strony /predictions/ (limit+offset), bez duplikatow po event.id."""
        preds: list = []
        widziane: set = set()
        offset = 0
        count = None
        for _ in range(_BZZ_MAX_STRON):
            dane = self._get("/predictions/", params={
                **params, "limit": _BZZ_LIMIT_STRONY, "offset": offset})
            if dane is None:
                logger.warning("Bzzoiro paginacja: brak odpowiedzi dla offset=%s, "
                               "zebrano %s z %s predykcji", offset, len(preds), count)
                return preds
            strona = dane.get("results") or []
            for pred in strona:
                eid = (pred.get("event") or {}).get("id")
                if eid is not None:
                    if eid in widziane:
                        continue
                    widziane.add(eid)
                preds.append(pred)
            if isinstance(dane.get("count"), int):
                count = dane["count"]
            # Offset rośnie o FAKTYCZNIE otrzymane rekordy — serwer może przyciąć limit.
            offset += len(strona)
            # v2 podaje `next`; jawne None = ostatnia strona.
            if not strona or (count is not None and offset >= count) \
                    or ("next" in dane and not dane["next"]):
                break
        else:
            logger.warning("Bzzoiro paginacja: osiagnieto limit %s stron, wynik moze byc niepelny",
                           _BZZ_MAX_STRON)
            return preds
        if count is not None and len(preds) < count:
            logger.warning("Bzzoiro paginacja: zebrano %s z %s predykcji", len(preds), count)
        return preds

    def predykcje_tygodnia(self, liga_kod: str = None) -> list:
        """
        Pobiera predykcje ML na caly tydzien z /predictions/.
        Zwraca liste slownikow z kompletna analiza ML i kursami.
        """
        data_od = datetime.now().strftime("%Y-%m-%d")
        data_do = (datetime.now() + timedelta(days=PEWNIACZEK_DNI)).strftime("%Y-%m-%d")
        params  = {"date_from": data_od, "date_to": data_do}

        liga_id = None
        if liga_kod:
            liga_id = self._LIGA_IDS.get(liga_kod)
        if liga_id:
            params["league_id"] = liga_id

        preds = self._pobierz_strony_predykcji(params)
        kursy = self._kursy_konsensusu(
            {(p.get("event") or {}).get("id") for p in preds}) if preds else {}

        wynik = []
        for pred in preds:
            ev = pred.get("event") or {}
            liga_str = ev.get("league_name") or "?"

            # Data/godzina z event_date ISO
            ev_date = str(ev.get("event_date", ""))
            data    = ev_date[:10]
            godzina = ev_date[11:16]

            pred_ml = _pred_ml_z_v2(pred.get("markets") or {})
            odds = kursy.get(ev.get("id"))

            wynik.append({
                "id":      ev.get("id"),
                "gosp":    ev.get("home_team"),
                "gosc":    ev.get("away_team"),
                "liga":    liga_str,
                "data":    data,
                "godzina": godzina,
                # Pelne ISO obok pocietych kawalkow. `data`/`godzina` sa
                # wycinkami po znakach, wiec GUBIA przesuniecie strefy, jesli
                # zrodlo je podaje — a konsument (`/matches/today`) musial przez
                # to zakladac UTC. Zalozenie bylo bledne co najmniej raz:
                # 04.09.2026 kreator proponowal mecze, ktore juz sie zaczely.
                # Nazwa `data_full` jest ta sama, ktorej uzywaja juz
                # `api_football` i `football_data`.
                "data_full": ev_date,
                "status":  ev.get("status", "notstarted"),
                "pred_ml": pred_ml,
                "odds":    odds,
            })
        return wynik

    def _wiersze_kursow(self, rynek: str) -> list[dict]:
        """Wszystkie strony /odds/ jednego rynku (strony po kolei, bo prowadzi kursor)."""
        wiersze: list[dict] = []
        sciezka: str | None = "/odds/"
        params: dict | None = {"bookmaker_slug": "consensus", "market": rynek,
                               "is_live": "false", "limit": _BZZ_LIMIT_STRONY}
        for _ in range(_BZZ_MAX_STRON_KURSOW):
            dane = self._get(sciezka, params=params)
            if dane is None:
                logger.warning("Bzzoiro kursy %s: brak odpowiedzi, dane niepelne", rynek)
                break
            wiersze += dane.get("results") or []
            # `next` to pelny URL z kursorem — idziemy za nim dokladnie.
            sciezka, params = dane.get("next"), None
            if not sciezka:
                break
        else:
            logger.warning("Bzzoiro kursy %s: limit %s stron, dane moga byc niepelne",
                           rynek, _BZZ_MAX_STRON_KURSOW)
        return wiersze

    def _kursy_konsensusu(self, event_ids: set) -> dict:
        """Kursy konsensusu z /odds/ dla podanych meczow: {event_id: odds}.

        Mecz bez pelnego 1X2 nie dostaje kursow (jak w v1: brak odds_home -> None).
        """
        zebrane: dict = {}
        with ThreadPoolExecutor(max_workers=_BZZ_WATKI_KURSOW) as pula:
            strony = pula.map(self._wiersze_kursow, _BZZ_RYNKI_KURSOW)
            for mapa, wiersze in zip(_BZZ_RYNKI_KURSOW.values(), strony):
                for w in wiersze:
                    klucz = mapa.get(w.get("outcome"))
                    if klucz and w.get("event_id") in event_ids:
                        zebrane.setdefault(w["event_id"], {})[klucz] = w.get("decimal_odds")

        wynik = {}
        for eid, k in zebrane.items():
            if all(k.get(x) is not None for x in ("home", "draw", "away")):
                wynik[eid] = {x: k.get(x) for x in
                              ("home", "draw", "away", "over_2_5", "under_2_5", "btts")}
        return wynik

    @staticmethod
    def porownaj_z_poisson(pw_pois: float, px_pois: float, pp_pois: float,
                            pred_ml: dict | None) -> dict:
        """
        Porownuje predykcje Poissona z ML Bzzoiro.
        Zwraca slownik z informacja o zgodnosci.
        """
        if not pred_ml:
            return {"zgodnosc": None, "opis": "Bzzoiro: brak danych ML"}

        try:
            wyp_ml = _bzz_parse_prob(pred_ml)
            if wyp_ml is None:
                return {"zgodnosc": None, "opis": "Bzzoiro: nieznany format danych ML"}
            ml_1, ml_x, ml_2 = wyp_ml[0], wyp_ml[1], wyp_ml[2]

            # Faworyt wg obu modeli
            faw_pois = "1" if pw_pois > max(px_pois, pp_pois) else (
                        "X" if px_pois > pp_pois else "2")
            faw_ml   = "1" if ml_1 > max(ml_x, ml_2) else (
                        "X" if ml_x > ml_2 else "2")

            zgodnosc = (faw_pois == faw_ml)

            # Roznica procentowa na faworycie
            if faw_pois == "1": r = abs(pw_pois - ml_1)
            elif faw_pois == "X": r = abs(px_pois - ml_x)
            else: r = abs(pp_pois - ml_2)

            alert = r > BZZOIRO_MAX_ROZN

            return {
                "zgodnosc":    zgodnosc,
                "alert":       alert,
                "ml_1":        round(ml_1,1),
                "ml_x":        round(ml_x,1),
                "ml_2":        round(ml_2,1),
                "roznica_max": round(r, 1),
                "faw_pois":    faw_pois,
                "faw_ml":      faw_ml,
                "opis": (
                    f"Poisson: 1={pw_pois:.0f}% X={px_pois:.0f}% 2={pp_pois:.0f}% | "
                    f"ML Bzzoiro: 1={ml_1:.0f}% X={ml_x:.0f}% 2={ml_2:.0f}%"
                    + (f" [ALERT: roznica {r:.0f}%!]" if alert else "")
                ),
            }
        except (KeyError, ValueError, TypeError, AttributeError):
            return {"zgodnosc": None, "opis": "Bzzoiro: blad parsowania ML"}


def _powod_api(r) -> str:
    """Pole `detail` z odpowiedzi bledu (przyciete); pusty napis gdy brak."""
    try:
        dane = r.json()
    except ValueError:
        logger.warning("Bzzoiro HTTP %s: odpowiedz bledu bez JSON", r.status_code)
        return ""
    detail = dane.get("detail") if isinstance(dane, dict) else None
    return str(detail or "")[:200]


def _pred_ml_z_v2(markets: dict) -> dict | None:
    """`markets` z /api/v2/predictions/ -> pred_ml w formacie E (prob_*).

    Wynik w formacie, ktory reszta kodu zna od v1, wiec konsumenci sie nie zmieniaja.
    Prawdopodobienstwa v2 sa w procentach 0-100 (tak jak w v1).
    """
    mr = markets.get("match_result") or {}
    # Komplet 1X2 albo nic — brak remisu/gosci jako 0 dawal zmyslone 100/0/0
    # (G-scrapers-2-5, Gemini 18.12).
    if any(mr.get(k) is None for k in ("prob_home", "prob_draw", "prob_away")):
        return None

    # Most likely score: "0-1" -> {"home": 0, "away": 1}.
    # G-9: brak/zepsuty wynik = None (nie zmyslone 1-1/1-0 — zatruwalo roznica_modeli).
    mls_raw = str((markets.get("score") or {}).get("most_likely") or "")
    mls: dict | None
    try:
        mg, ma = mls_raw.split("-", 1)
        mls = {"home": int(mg), "away": int(ma)}
    except (ValueError, AttributeError):
        mls = None

    xg = markets.get("expected_goals") or {}
    return {
        "prob_home_win": mr["prob_home"],
        "prob_draw":     mr["prob_draw"],
        "prob_away_win": mr["prob_away"],
        # Brak rynku = None, nie 0% (parser odroznia brak od zera).
        "prob_over_25":  (markets.get("over_under") or {}).get("prob_over_25"),
        "prob_btts_yes": (markets.get("btts") or {}).get("prob_yes"),
        "most_likely_score": mls,
        "expected_home_goals": xg.get("home"),
        "expected_away_goals": xg.get("away"),
    }


def _liczba(v: object) -> float | None:
    """Liczba bez zgadywania skali; None, gdy pusta albo nieliczbowa."""
    if v is None:
        return None
    try:
        return float(str(v).strip().rstrip("%"))
    except ValueError:
        logger.warning("Bzzoiro: prawdopodobienstwo %r nie jest liczba", v)
        return None


def _bzz_parse_prob(pred_ml: dict) -> tuple:
    """
    Uniwersalny parser Bzzoiro – WSZYSTKIE znane formaty API sports.bzzoiro.com.

    Zbadane formaty:
      Format A: {percent: {home:"55%", draw:"25%", away:"20%"}}  <- GLOWNY
      Format B: {home_win_prob:0.55, draw_prob:0.25, away_win_prob:0.20}
      Format C: {home:55, draw:25, away:20}
      Format D: zagniezdzone {predictions:{...}} lub {prediction:{...}}

    Zwraca (pw, pr, pp, bt, o25) jako procenty 0-100; bt/o25 = None gdy API ich
    nie podalo (brak, nie 0%). Cala krotka = None, gdy brak 1X2.
    """
    if not pred_ml or not isinstance(pred_ml, dict):
        return None

    def p(v):
        """Procent 0-100 albo None, gdy wartosci brak / nie da sie sparsowac."""
        if v is None:
            return None
        try:
            f = float(str(v).strip().rstrip('%'))
            # UWAGA: granica 1.0 jest niejednoznaczna.
            # Uzywamy SCISLEGO < 1.0 zamiast <= 1.0:
            #   0.55 → ulamek → *100 = 55.0  ✓
            #   1.0  → procent → 1.0          ✓ (1% to rzadkie ale poprawne)
            #   55.0 → procent → 55.0         ✓
            # Ograniczenie: wartosc 0<f<1 jest ZAWSZE ulamkiem, wiec "0.5%"
            # zapisane jako procent bylo by odczytane jako 50% (API tego nie robi).
            return f * 100 if 0 < f < 1.0 else f
        except (ValueError, TypeError):
            return None

    def p0(v):
        """Jak `p`, ale dla 1X2: brak = 0.0 (suma < 5 odrzuca caly format)."""
        w = p(v)
        return 0.0 if w is None else w

    def pierwsza(*wartosci):
        """Pierwsza wartosc inna niz None (0 jest prawdziwa wartoscia)."""
        return next((v for v in wartosci if v is not None), None)

    def norm(pw, pr, pp, bt=None, o25=None):
        """Normalizuje 1X2 do 100%; bt/o25 None zostaja None (brak, nie 0%)."""
        s = pw + pr + pp or 100.0

        def klamra(v):
            return None if v is None else round(min(max(v, 0), 100), 1)

        return (round(pw/s*100, 1), round(pr/s*100, 1),
                round(100 - pw/s*100 - pr/s*100, 1),
                klamra(bt), klamra(o25))

    # Format A: percent.home/draw/away (glowny format Bzzoiro)
    pct = pred_ml.get("percent") or pred_ml.get("percentages")
    if isinstance(pct, dict):
        pw, pr, pp = p0(pct.get("home")), p0(pct.get("draw")), p0(pct.get("away"))
        if pw + pr + pp > 5:
            bt  = p(pierwsza(pct.get("btts"), pred_ml.get("btts")))
            o25 = p(pierwsza(pct.get("over_2_5"), pred_ml.get("over_2_5")))
            return norm(pw, pr, pp, bt, o25)

    # Format B: home_win_prob / draw_prob / away_win_prob
    if "home_win_prob" in pred_ml:
        pw = p0(pred_ml.get("home_win_prob"))
        pr = p0(pred_ml.get("draw_prob"))
        pp = p0(pred_ml.get("away_win_prob"))
        if pw + pr + pp > 5:
            return norm(pw, pr, pp,
                        p(pred_ml.get("btts")),
                        p(pred_ml.get("over_2_5")))

    # Format E: prob_home_win / prob_draw / prob_away_win (aktualny /predictions/ API)
    if "prob_home_win" in pred_ml:
        pw = p0(pred_ml.get("prob_home_win"))
        pr = p0(pred_ml.get("prob_draw"))
        pp = p0(pred_ml.get("prob_away_win"))
        surowe = [_liczba(pred_ml.get(k)) for k in
                  ("prob_home_win", "prob_draw", "prob_away_win")]
        if None not in surowe and sum(surowe) > 5:
            # Suma mowi, ze to procenty — wtedy 0.7 znaczy 0.7%, nie 70%.
            # `p` zgaduje skale dla kazdej liczby osobno i robilo z outsidera 41%.
            return norm(*surowe,
                        _liczba(pred_ml.get("prob_btts_yes")),
                        _liczba(pred_ml.get("prob_over_25")))
        if pw + pr + pp > 5:
            return norm(pw, pr, pp,
                        p(pred_ml.get("prob_btts_yes")),
                        p(pred_ml.get("prob_over_25")))

    # Format C: home/draw/away bezposrednio
    if all(k in pred_ml for k in ("home", "draw", "away")):
        pw, pr, pp = p0(pred_ml["home"]), p0(pred_ml["draw"]), p0(pred_ml["away"])
        if pw + pr + pp > 5:
            return norm(pw, pr, pp)

    # Format D: zagniezdzone predictions/prediction
    nested = pred_ml.get("predictions") or pred_ml.get("prediction")
    if isinstance(nested, dict):
        return _bzz_parse_prob(nested)

    return None
