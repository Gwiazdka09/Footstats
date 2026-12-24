#!/usr/bin/env python
"""Dwa pomiary ramienia rynku w mieszance z Poissonem:

1. waga ramienia Bzzoiro (`ENSEMBLE_MARKET_WEIGHT`): 0,70 kontra 0,50 i 0,85;
2. kursy zamiast ML Bzzoiro (`ENSEMBLE_RAMIE_RYNKU`).

Reguły ustalone Z GÓRY 2026-12-24 w `docs/obserwacja_modelu.md`; tu jest tylko ich
zapis w kodzie. Przed końcem zbierania skrypt podaje wyłącznie licznik, bez wyniku:
podglądanie w trakcie i decyzja „bo już widać" psuje pomiar jednorazowy.

Tylko odczyt:  python scripts/pomiar_ramienia_rynku.py
"""
from __future__ import annotations

import math
import sys
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from footstats.utils.betting import oblicz_tip_correct  # noqa: E402

PROG_N = 400
WAGA_RYNKU = 0.70
MIN_POPRAWA_1X2 = 0.003
MIN_Z_1X2 = 2.0
MIN_Z_O25 = -1.5  # Over 2.5 „nie gorszy": z powyżej tej granicy
_EPS = 1e-6

# Waga: oceny z 18–31.12, liczone od 4.01 (mecze muszą się rozliczyć). Dwie próby
# naraz, więc próg z po poprawce Bonferroniego (0,05 / 2).
WAGI_PROBNE = (0.50, 0.85)
PROG_N_WAGI = 200
MIN_Z_WAGI = 2.24
DATA_POMIARU_WAGI = date(2027, 1, 4)

_ZAPYTANIE_WAGI = """
    SELECT DISTINCT ON (team_home, team_away, match_date)
           actual_result,
           p_pois_home, p_pois_draw, p_pois_away, p_pois_o25,
           p_rynek_home, p_rynek_draw, p_rynek_away, p_rynek_o25
    FROM model_log
    WHERE model_source = 'poisson-dc' AND actual_result IS NOT NULL
      AND created_at >= '2026-12-18' AND created_at < '2027-01-01'
      AND p_pois_home IS NOT NULL AND p_pois_draw IS NOT NULL
      AND p_pois_away IS NOT NULL AND p_pois_o25 IS NOT NULL
      AND p_rynek_home IS NOT NULL AND p_rynek_draw IS NOT NULL
      AND p_rynek_away IS NOT NULL AND p_rynek_o25 IS NOT NULL
    ORDER BY team_home, team_away, match_date, created_at DESC, id DESC
"""

# Najnowszy wiersz na mecz, tylko komplet trzech ramion.
_ZAPYTANIE = """
    SELECT DISTINCT ON (team_home, team_away, match_date)
           actual_result,
           p_pois_home, p_pois_draw, p_pois_away, p_pois_o25,
           p_rynek_home, p_rynek_draw, p_rynek_away, p_rynek_o25,
           p_kursy_home, p_kursy_draw, p_kursy_away, p_kursy_o25
    FROM model_log
    WHERE model_source = 'poisson-dc' AND actual_result IS NOT NULL
      AND p_pois_home IS NOT NULL AND p_pois_draw IS NOT NULL
      AND p_pois_away IS NOT NULL AND p_pois_o25 IS NOT NULL
      AND p_rynek_home IS NOT NULL AND p_rynek_draw IS NOT NULL
      AND p_rynek_away IS NOT NULL AND p_rynek_o25 IS NOT NULL
      AND p_kursy_home IS NOT NULL AND p_kursy_draw IS NOT NULL
      AND p_kursy_away IS NOT NULL AND p_kursy_o25 IS NOT NULL
    ORDER BY team_home, team_away, match_date, created_at DESC, id DESC
"""


class Porownanie(NamedTuple):
    """Średnia poprawa log-loss na mecz (dodatnia = próbowany wariant lepszy) i jej z."""
    n: int
    poprawa: float
    z: float


def _log_loss(p: float) -> float:
    return -math.log(min(1.0 - _EPS, max(_EPS, p)))


def _mieszanka(wiersz: dict, ramie: str, sufiksy: tuple[str, ...], waga: float) -> list[float]:
    """(1 − waga)·Poisson + waga·ramię dla podanych wyjść, skala procentowa jak w dzienniku."""
    return [(1.0 - waga) * float(wiersz[f"p_pois_{s}"])
            + waga * float(wiersz[f"{ramie}_{s}"]) for s in sufiksy]


def strata_1x2(wiersz: dict, ramie: str, waga: float = WAGA_RYNKU) -> float | None:
    """Log-loss 1X2 mieszanki z danym ramieniem; None, gdy wyniku nie da się ocenić."""
    p = _mieszanka(wiersz, ramie, ("home", "draw", "away"), waga)
    for tip, wartosc in zip(("1", "X", "2"), p):
        trafiony = oblicz_tip_correct(tip, wiersz["actual_result"])
        if trafiony is None:
            return None
        if trafiony:
            return _log_loss(wartosc / sum(p))
    return None


def strata_o25(wiersz: dict, ramie: str, waga: float = WAGA_RYNKU) -> float | None:
    """Log-loss Over 2.5 mieszanki z danym ramieniem."""
    trafiony = oblicz_tip_correct("OVER 2.5", wiersz["actual_result"])
    if trafiony is None:
        return None
    p = _mieszanka(wiersz, ramie, ("o25",), waga)[0] / 100.0
    return _log_loss(p if trafiony else 1.0 - p)


Strata = Callable[..., "float | None"]


def porownaj(wiersze: list[dict], strata: Strata, ramie: str = "p_kursy",
             waga: float = WAGA_RYNKU) -> Porownanie:
    """Różnica sparowana mecz po meczu: strata dzisiejsza (Bzzoiro 0,70) minus wariantu."""
    pary = ((strata(w, "p_rynek"), strata(w, ramie, waga)) for w in wiersze)
    roznice = [dzis - wariant for dzis, wariant in pary
               if dzis is not None and wariant is not None]
    n = len(roznice)
    if n < 2:
        return Porownanie(n, 0.0, 0.0)
    srednia = sum(roznice) / n
    wariancja = sum((r - srednia) ** 2 for r in roznice) / (n - 1)
    blad = math.sqrt(wariancja / n)
    return Porownanie(n, srednia, srednia / blad if blad > 0 else 0.0)


def werdykt(x12: Porownanie, o25: Porownanie, min_z: float = MIN_Z_1X2) -> bool:
    """Reguła akceptacji z 2026-12-24 (wspólna dla obu pomiarów), bez uznaniowości."""
    return (x12.poprawa >= MIN_POPRAWA_1X2 and x12.z >= min_z
            and o25.z > MIN_Z_O25)


def raport(wiersze: list[dict]) -> str:
    """Tekst raportu; poniżej progu tylko licznik."""
    ocenialne = [w for w in wiersze if strata_1x2(w, "p_kursy") is not None]
    if len(ocenialne) < PROG_N:
        return (f"Zebrano {len(ocenialne)} z {PROG_N} meczów. Wynik celowo ukryty"
                " do końca zbierania (reguła z 2026-12-24).")
    x12, o25 = porownaj(ocenialne, strata_1x2), porownaj(ocenialne, strata_o25)
    decyzja = ("SPEŁNIONA → można zaproponować ENSEMBLE_RAMIE_RYNKU=kursy"
               if werdykt(x12, o25) else "NIESPEŁNIONA → zostaje Bzzoiro")
    return "\n".join([
        f"1X2:      n={x12.n}  poprawa {x12.poprawa:+.4f}  z={x12.z:+.2f}"
        f"  (próg {MIN_POPRAWA_1X2:+.3f}, z≥{MIN_Z_1X2})",
        f"Over 2.5: n={o25.n}  poprawa {o25.poprawa:+.4f}  z={o25.z:+.2f}"
        f"  (próg z>{MIN_Z_O25})",
        f"Reguła {decyzja}",
    ])


def raport_wagi(wiersze: list[dict], dzis: date) -> str:
    """Pomiar wagi Bzzoiro; przed terminem albo przy małej próbie tylko licznik."""
    ocenialne = [w for w in wiersze if strata_1x2(w, "p_rynek") is not None]
    if dzis < DATA_POMIARU_WAGI or len(ocenialne) < PROG_N_WAGI:
        return (f"Zebrano {len(ocenialne)} meczów (potrzeba {PROG_N_WAGI}, pomiar od"
                f" {DATA_POMIARU_WAGI}). Wynik celowo ukryty (reguła z 2026-12-24).")
    linie, dobre = [], []
    for waga in WAGI_PROBNE:
        x12 = porownaj(ocenialne, strata_1x2, "p_rynek", waga)
        o25 = porownaj(ocenialne, strata_o25, "p_rynek", waga)
        linie.append(f"waga {waga:.2f}: n={x12.n}  1X2 {x12.poprawa:+.4f} z={x12.z:+.2f}"
                     f"  Over 2.5 {o25.poprawa:+.4f} z={o25.z:+.2f}")
        if werdykt(x12, o25, MIN_Z_WAGI):
            dobre.append((x12.poprawa, waga))
    linie.append(f"Reguła SPEŁNIONA → można zaproponować wagę {max(dobre)[1]:.2f}"
                 if dobre else f"Reguła NIESPEŁNIONA → zostaje {WAGA_RYNKU:.2f}")
    return "\n".join(linie)


def main() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except (AttributeError, ValueError):
        pass
    from footstats.utils.db import connect

    with connect() as conn:
        wagi = [dict(w) for w in conn.execute(_ZAPYTANIE_WAGI).fetchall()]
        kursy = [dict(w) for w in conn.execute(_ZAPYTANIE).fetchall()]
    print("=== 1. Waga ramienia Bzzoiro ===\n" + raport_wagi(wagi, date.today()))
    print("\n=== 2. Kursy zamiast Bzzoiro ===\n" + raport(kursy))


if __name__ == "__main__":
    main()
