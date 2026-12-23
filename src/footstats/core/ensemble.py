import logging
import math
import os

logger = logging.getLogger(__name__)

_DEFAULT_WEIGHTS = {"poisson": 0.70, "bzzoiro": 0.30}  # A/B 16.4: 70/30 minimalizuje log-loss (0.961 vs 1.027 przy 45/55)


def _env_market_weight() -> dict | None:
    """Globalny override wagi rynku przez env `ENSEMBLE_MARKET_WEIGHT` (0..1).

    Walk-forward A/B 06-25 (n=7934, OOS): przeważenie ku rynkowi monotonicznie podnosi
    trafność — 70/30→51.8%, 30/70→52.8%, 0/100→53.2% (rynek sharp, model dusił sygnał).
    Rekomendowane `ENSEMBLE_MARKET_WEIGHT=0.70` (=30/70, zostawia głos modelu na value).
    DEFAULT (env nieustawiony) = zachowanie obecne (per-league / 70/30) → zero zmiany prod.
    Flip dopiero PO walidacji (~88 fresh) — zmiana warstwy predykcji.
    """
    raw = os.getenv("ENSEMBLE_MARKET_WEIGHT", "").strip()
    if not raw:
        return None
    try:
        wb = float(raw)
    except ValueError:
        return None
    if not 0.0 <= wb <= 1.0:
        return None
    return {"poisson": round(1.0 - wb, 4), "bzzoiro": round(wb, 4)}


def get_weights_for_league(liga: str | None = None) -> dict:
    """Wagi ensemble (model/rynek). Kolejność: env override → default 70/30.

    NIE ładujemy już ensemble_optimizer.load_weights (ensemble_weights.json):
    optymalizator liczył wagi na FABRYKOWANYCH probach (p_poisson=conf*0.9,
    p_bzzoiro=conf*1.1 — nie realne wyjścia modeli), a wynik trafiał do live
    predykcji. Do czasu przeliczenia na realnych probach prod używa zwalidowanego
    A/B default 70/30 (lub env override). `liga` zostaje w sygnaturze — per-league
    wróci po realnej kalibracji. Moduł ensemble_optimizer zostaje (offline).
    """
    override = _env_market_weight()
    if override is not None:
        return override
    return _DEFAULT_WEIGHTS


def effective_market_weight(liga: str | None = None) -> float:
    """Efektywna waga ramienia rynku (0..1), taka jaka realnie użyje `ensemble_probs`.

    Znormalizowana tak samo jak w blendzie (bzzoiro / (poisson + bzzoiro)), więc
    wartość zapisana w `model_log` pozwala odtworzyć wynik blendu 1:1.
    """
    w = get_weights_for_league(liga)
    wp = w.get("poisson", 0.45)
    wb = w.get("bzzoiro", 0.55)
    return wb / (wp + wb)


def ramie_rynku_z_kursow() -> bool:
    """Czy waga rynku ma isc na KURSY zamiast na ML Bzzoiro (env `ENSEMBLE_RAMIE_RYNKU`).

    Domyslnie NIE. Waga 0.70 byla strojona walk-forwardem na odmarzowionych
    kursach, a produkcja podstawia pod nia `pred_ml` Bzzoiro. Pomiar 24.12.2026
    na `model_log`: mieszanka gorsza od samych kursow przedmeczowych (n=1127,
    1X2 +0.0053 log-loss, z=2.06; Over 2.5 +0.0070, z=3.48). Wlaczenie dopiero po
    pomiarze wg reguly z `docs/obserwacja_modelu.md`.
    """
    return os.getenv("ENSEMBLE_RAMIE_RYNKU", "bzzoiro").strip().lower() == "kursy"


def _odmarzuj(kursy: list) -> list[float] | None:
    """Kursy jednego rynku -> prawdopodobienstwa w % (proporcjonalnie), suma 100.

    None, gdy ktorykolwiek kurs jest pusty, nieliczbowy albo <= 1 — niepelny
    rynek nie daje sie odmarzowic, a zgadywanie brakujacej ceny to zmyslanie.
    """
    if any(k is None or k == "" for k in kursy):
        return None
    try:
        liczby = [float(str(k).replace(",", ".")) for k in kursy]
    except ValueError:
        logger.warning("Kursy nie do odczytania %r — mecz bez ramienia kursow", kursy)
        return None
    if any(not math.isfinite(k) or k <= 1.0 for k in liczby):
        return None
    odwrotnosci = [1.0 / k for k in liczby]
    suma = sum(odwrotnosci)
    return [100.0 * o / suma for o in odwrotnosci]


def prob_z_kursow(odds: dict | None) -> dict | None:
    """Ramie rynku z kursow konsensusu: {pw, pr, pp, o25} w %, bez marzy.

    None bez kompletu 1X2. `o25` = None, gdy brakuje ktorejs strony linii 2.5.
    BTTS pomijamy: zrodlo podaje tylko cene "TAK", a z jednej strony marzy
    odjac sie nie da.
    """
    if not isinstance(odds, dict):
        return None
    p1x2 = _odmarzuj([odds.get(k) for k in ("home", "draw", "away")])
    if p1x2 is None:
        return None
    gole = _odmarzuj([odds.get(k) for k in ("over_2_5", "under_2_5")])
    return {"pw": p1x2[0], "pr": p1x2[1], "pp": p1x2[2],
            "o25": gole[0] if gole else None}


def ensemble_probs(
    p_poisson: dict,
    p_bzzoiro: dict,
    wagi: dict | None = None,
    liga: str | None = None,
) -> dict:
    """Ważona średnia prawdopodobieństw z dwóch modeli. Liga → per-league weights."""
    w = wagi or get_weights_for_league(liga)
    wp = w.get("poisson", 0.45)
    wb = w.get("bzzoiro", 0.55)

    if not p_poisson and not p_bzzoiro:
        return {}

    all_keys = set(p_poisson.keys()) | set(p_bzzoiro.keys())
    result = {}

    for key in all_keys:
        # None w jednym ramieniu = brak danych: bierzemy drugie ramie, bez
        # mieszania z zerem (wczesniej brak Over 2.5 u Bzzoiro = 0.0 z waga 0.30).
        vp = p_poisson.get(key)
        vb = p_bzzoiro.get(key)
        if vp is not None and vb is not None:
            result[key] = (vp * wp + vb * wb) / (wp + wb)
        else:
            result[key] = vp if vp is not None else vb

    return result


def get_roznica(p_ensemble: dict, p_poisson: dict, p_bzzoiro: dict) -> float:
    """Maksymalna różnica między Poisson a Bzzoiro dla win/draw/loss."""
    keys = ["win", "draw", "loss"]
    max_diff = 0.0
    for k in keys:
        if k in p_poisson and k in p_bzzoiro:
            max_diff = max(max_diff, abs(p_poisson[k] - p_bzzoiro[k]))
    return max_diff
