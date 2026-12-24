"""dc_mle.py — Dixon-Coles MLE per liga, ważony czasowo (model poboczny / cień).

Estymuje jednocześnie atak/obronę każdej drużyny ligi, atut domowy i rho
(korekta niskich wyników) metodą największej wiarygodności z wagami
exp(-xi * dni_wstecz) i regularyzacją L2 (ściąganie sił ku średniej ligi).

W odróżnieniu od ilorazów z `core/form.py` MLE koryguje siłę rywali
w terminarzu. Pomysł: P-uczenie-3 (docs/gemini_pomysly_uczenie_2026-12-21.md).

STATUS: CIEŃ. Wynik trafia wyłącznie do `model_log.p_dcmle_*` (przez `ramie_cienia`)
i nie wpływa na żadną predykcję. Walk-forward 24.12.2026 (39 lig, dwa rozłączne
okresy): lepszy od classic + bayes o 0,0051 (n=11 917, z=3,34) i 0,0070
(n=16 828, z=5,42) log-loss 1X2. Od kursów bukmacherskich dalej GORSZY.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy.optimize import minimize, minimize_scalar
from scipy.stats import poisson

XI_DOMYSLNE = 0.0019     # ~ półokres 1 rok (Dixon-Coles 1997)
RIDGE_DOMYSLNE = 1.0
MAKS_GOLI = 10
MIN_MECZOW = 60
OKNO_DNI = 1100          # 3 sezony; tyle mial walk-forward z 24.12.2026
_KLUCZ_CACHE = "_footstats_dc_mle"


@dataclass(frozen=True)
class ParametryDC:
    """Dopasowane parametry jednej ligi."""
    druzyny: tuple[str, ...]
    atak: np.ndarray
    obrona: np.ndarray
    mu: float
    dom: float
    rho: float
    n_meczow: int

    def indeks(self, druzyna: str) -> int | None:
        return self.druzyny.index(druzyna) if druzyna in self.druzyny else None


def _wagi(daty: pd.Series, cutoff: pd.Timestamp, xi: float) -> np.ndarray:
    dni = (cutoff - pd.to_datetime(daty)).dt.days.to_numpy(dtype=float)
    return np.exp(-xi * np.clip(dni, 0.0, None))


def _tau(x: np.ndarray, y: np.ndarray, lh: np.ndarray, la: np.ndarray, rho: float) -> np.ndarray:
    t = np.ones_like(lh)
    m00 = (x == 0) & (y == 0)
    m01 = (x == 0) & (y == 1)
    m10 = (x == 1) & (y == 0)
    m11 = (x == 1) & (y == 1)
    t[m00] = 1 - lh[m00] * la[m00] * rho
    t[m01] = 1 + lh[m01] * rho
    t[m10] = 1 + la[m10] * rho
    t[m11] = 1 - rho
    return t


def dopasuj_lige(
    mecze: pd.DataFrame,
    cutoff: pd.Timestamp,
    xi: float = XI_DOMYSLNE,
    ridge: float = RIDGE_DOMYSLNE,
) -> ParametryDC | None:
    """Dopasuj parametry na meczach ŚCIŚLE przed `cutoff` (kolumny date/home/away/hg/ag).

    Zwraca None gdy za mało meczów (< MIN_MECZOW) — brak historii to nie zero.
    """
    cutoff = pd.Timestamp(cutoff)
    hist = mecze[(pd.to_datetime(mecze["date"]) < cutoff)].dropna(subset=["hg", "ag"])
    if len(hist) < MIN_MECZOW:
        return None

    druzyny = tuple(sorted(set(hist["home"]) | set(hist["away"])))
    idx = {d: i for i, d in enumerate(druzyny)}
    h = hist["home"].map(idx).to_numpy()
    a = hist["away"].map(idx).to_numpy()
    x = hist["hg"].to_numpy(dtype=float)
    y = hist["ag"].to_numpy(dtype=float)
    w = _wagi(hist["date"], cutoff, xi)
    n = len(druzyny)

    def nll_grad(theta: np.ndarray) -> tuple[float, np.ndarray]:
        at, ob = theta[:n], theta[n:2 * n]
        mu, dom = theta[2 * n], theta[2 * n + 1]
        log_lh = mu + dom + at[h] - ob[a]
        log_la = mu + at[a] - ob[h]
        lh, la = np.exp(log_lh), np.exp(log_la)
        nll = -np.sum(w * (x * log_lh - lh + y * log_la - la))
        nll += ridge * (np.sum(at ** 2) + np.sum(ob ** 2))
        rh = w * (x - lh)            # d/d log_lh
        ra = w * (y - la)            # d/d log_la
        g = np.zeros_like(theta)
        np.add.at(g[:n], h, -rh)
        np.add.at(g[:n], a, -ra)
        np.add.at(g[n:2 * n], a, rh)
        np.add.at(g[n:2 * n], h, ra)
        g[:n] += 2 * ridge * at
        g[n:2 * n] += 2 * ridge * ob
        g[2 * n] = -np.sum(rh + ra)
        g[2 * n + 1] = -np.sum(rh)
        return nll, g

    theta0 = np.zeros(2 * n + 2)
    theta0[2 * n] = np.log(max((x.mean() + y.mean()) / 2, 0.1))
    wynik = minimize(nll_grad, theta0, jac=True, method="L-BFGS-B",
                     options={"maxiter": 500})
    th = wynik.x
    at, ob, mu, dom = th[:n], th[n:2 * n], float(th[2 * n]), float(th[2 * n + 1])

    lh = np.exp(mu + dom + at[h] - ob[a])
    la = np.exp(mu + at[a] - ob[h])

    def nll_rho(rho: float) -> float:
        t = _tau(x, y, lh, la, rho)
        if np.any(t <= 0):
            return 1e12
        return -float(np.sum(w * np.log(t)))

    rho = float(minimize_scalar(nll_rho, bounds=(-0.2, 0.2), method="bounded").x)
    return ParametryDC(druzyny, at, ob, mu, dom, rho, len(hist))


def macierz(lh: float, la: float, rho: float, n: int = MAKS_GOLI) -> np.ndarray:
    """Macierz P(gole_gosp=i, gole_gosc=j) z korektą tau, znormalizowana do 1."""
    m = np.outer(poisson.pmf(np.arange(n + 1), lh), poisson.pmf(np.arange(n + 1), la))
    m[0, 0] *= 1 - lh * la * rho
    m[0, 1] *= 1 + lh * rho
    m[1, 0] *= 1 + la * rho
    m[1, 1] *= 1 - rho
    m = np.clip(m, 0.0, None)
    return m / m.sum()


def przewiduj(par: ParametryDC, gosp: str, gosc: str) -> dict | None:
    """Prawdopodobieństwa 1X2 / Over 0.5-4.5 / BTTS (ułamki 0-1). None gdy drużyna nieznana."""
    ig, ia = par.indeks(gosp), par.indeks(gosc)
    if ig is None or ia is None:
        return None
    lh = float(np.exp(par.mu + par.dom + par.atak[ig] - par.obrona[ia]))
    la = float(np.exp(par.mu + par.atak[ia] - par.obrona[ig]))
    m = macierz(lh, la, par.rho)
    suma = np.add.outer(np.arange(m.shape[0]), np.arange(m.shape[1]))
    wynik = {
        "lambda_h": lh, "lambda_a": la,
        "p_home": float(np.tril(m, -1).sum()),
        "p_draw": float(np.trace(m)),
        "p_away": float(np.triu(m, 1).sum()),
        "btts": float(m[1:, 1:].sum()),
    }
    for linia in (0.5, 1.5, 2.5, 3.5, 4.5):
        wynik[f"over{str(linia).replace('.', '')}"] = float(m[suma > linia].sum())
    return wynik


def _liga_wspolna(df_mecze: pd.DataFrame, gosp: str, gosc: str) -> str | None:
    """Liga ostatniego meczu, o ile OBIE druzyny graly ostatnio w tej samej."""
    ligi = []
    for d in (gosp, gosc):
        jej = df_mecze[(df_mecze["gospodarz"] == d) | (df_mecze["goscie"] == d)]
        if jej.empty:
            return None
        ligi.append(jej.loc[jej["data"].idxmax(), "league"])
    return str(ligi[0]) if ligi[0] == ligi[1] else None


def ramie_cienia(gosp: str, gosc: str, df_mecze: pd.DataFrame) -> dict | None:
    """Prawdopodobienstwa DC-MLE w % ({pw, pr, pp, bt, o25}) dla ramki produkcyjnej.

    Parametry ligi licza sie raz na ramke (cache jak w `poisson`), wiec koszt to
    ~20 ms na lige, nie na mecz. None: brak kolumny ligi, druzyna bez historii,
    pary z dwoch lig (puchar) albo za malo meczow.
    """
    from footstats.core.poisson import _cache_ramki, _kanoniczne_nazwy

    if not {"league", "data"} <= set(df_mecze.columns):
        return None
    g, a = _kanoniczne_nazwy(df_mecze, gosp, gosc)
    liga = _liga_wspolna(df_mecze, g, a)
    if liga is None:
        return None

    cache = _cache_ramki(df_mecze).setdefault(_KLUCZ_CACHE, {})
    if liga not in cache:
        mecze = df_mecze[df_mecze["league"] == liga].rename(columns={
            "gospodarz": "home", "goscie": "away", "gole_g": "hg", "gole_a": "ag"})
        mecze = mecze[["data", "home", "away", "hg", "ag"]].rename(columns={"data": "date"})
        daty = pd.to_datetime(mecze["date"])
        cutoff = daty.max() + pd.Timedelta(days=1)
        cache[liga] = dopasuj_lige(mecze[daty >= cutoff - pd.Timedelta(days=OKNO_DNI)], cutoff)
    par = cache[liga]
    p = przewiduj(par, g, a) if par else None
    if p is None:
        return None
    return {"pw": 100 * p["p_home"], "pr": 100 * p["p_draw"], "pp": 100 * p["p_away"],
            "bt": 100 * p["btts"], "o25": 100 * p["over25"]}
