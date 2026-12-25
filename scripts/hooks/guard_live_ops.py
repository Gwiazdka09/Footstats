#!/usr/bin/env python3
"""PreToolUse guard — blokuje LOKALNE odpalenie LIVE pipeline'u.

Cel: pipeline produkcyjny (kupony na Telegram + zapis do prod Neon) działa
w Cloud Run Jobs (patrz docs/cloud_migration.md). Ręczne odpalenie live agenta
z lokalnej maszyny grozi podwójnymi kuponami na Telegram i zapisem do prod DB.

Mechanizm: Claude Code przekazuje payload hooka jako JSON na stdin. Jeśli komenda
Bash uruchamia live agenta, skrypt wypisuje powód na stderr i zwraca exit 2 →
Claude Code blokuje wywołanie. Escape hatch: ustaw FOOTSTATS_ALLOW_LIVE=1.

Blokowane są WYŁĄCZNIE realne uruchomienia modułów (anchor na `footstats.<modul>`),
nie testy (`tests/test_evening_agent.py`). Faza draft też zapisuje kupon i wysyła
Telegram, więc od 25.12.2026 z `daily_agent` przechodzi tylko podgląd `--dry-run`.
"""
from __future__ import annotations

import json
import os
import re
import sys

# Interpreter z opcjami, ale bez `-m`: `python -m ruff check plik.py` tylko czyta plik.
_PYTHON = r"\bpy(?:thon)?[\w.]*\s+(?:-(?:[XW]\s*\S+|(?!m\b)\w+)\s+)*"

# Podgląd liczy się tylko jako osobny argument tej komendy. Flaga w komentarzu (`#`)
# albo w nazwie pliku z przekierowania (`> x--dry-run.log`) niczego nie wyłącza.
_BEZ_PODGLADU = r"(?![^;&|\n#<>]*[ \t](?:{}|--help)(?=[\s;&|)]|$))"

# Anchor na `footstats.<modul>` (kropka) → NIE łapie `tests/test_evening_agent.py`.
_LIVE_PATTERNS: tuple[str, ...] = (
    # daily_agent w fazie final — także z --dry-run
    r"footstats\.daily_agent\b.*--faza[ =]+final",
    r"footstats[/\\]daily_agent\.py\b.*--faza[ =]+final",
    # evening_agent zawsze pisze do prod (settlement + Telegram)
    r"-m[ =]+footstats\.evening_agent\b",
    r"footstats[/\\]evening_agent\.py\b",
    # daily_agent i operator_agent bez --dry-run: kupon do bazy + Telegram
    r"-m[ =]+footstats\.(?:daily|operator)_agent\b" + _BEZ_PODGLADU.format("--dry-run"),
    _PYTHON + r"(?:\S*[/\\])?footstats[/\\](?:daily|operator)_agent\.py\b" + _BEZ_PODGLADU.format("--dry-run"),
    # start joba i rozliczanie wprost na bazie z DATABASE_URL
    r"(?:^|[;&|(]\s*|\b(?:ba)?sh\s+(?:-\w+\s+)*|=\S+\s+)(?:[^\s;&|]*[/\\])?run_job\.sh\b",
    _PYTHON + r"(?:\S*[/\\])?settle_coupons\.py\b" + _BEZ_PODGLADU.format("--dry"),
)

# Furtka jako przypisanie powłokowe, nie dowolna wzmianka: `echo
# MOJE_FOOTSTATS_ALLOW_LIVE=1` nie jest świadomym override'em. Wyłącznie `=1` —
# literówka albo `=0` cicho zdejmowałyby blokadę.
_ALLOW_PREFIX = re.compile(r"(?:^|[;&|]\s*|\s)FOOTSTATS_ALLOW_LIVE=1(?:\s|$)")

_MSG = (
    "BLOKADA (guard_live_ops): komenda uruchamia LIVE pipeline lokalnie "
    "(prod Neon + Telegram).\n"
    "Pipeline produkcyjny działa w Cloud Run Jobs — patrz docs/cloud_migration.md.\n"
    "Jeśli naprawdę musisz odpalić lokalnie: dodaj FOOTSTATS_ALLOW_LIVE=1 przed komendą.\n"
)


def main() -> int:
    # Windows: stderr bywa cp1250 → polskie znaki w komunikacie się psują.
    try:
        sys.stderr.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass

    # Świadomy override ze środowiska hooka (zmienna w profilu powłoki).
    if os.environ.get("FOOTSTATS_ALLOW_LIVE") == "1":
        return 0

    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return 0  # nie umiem sparsować → nie blokuj (fail-open, brak fałszywych alarmów)

    command = (payload.get("tool_input") or {}).get("command", "")
    if not command:
        return 0

    # Ta sama furtka jako PREFIKS komendy — dokładnie forma, którą podaje `_MSG`.
    # Do 31.08 komunikat obiecywał wyjście, którego nie było: prefiks `VAR=1 cmd`
    # żyje w powłoce uruchamianej PÓŹNIEJ, a hook czytał własne `os.environ`.
    # Kto posłuchał komunikatu, dostawał tę samą blokadę drugi raz.
    if _ALLOW_PREFIX.search(command):
        return 0

    for pattern in _LIVE_PATTERNS:
        if re.search(pattern, command, re.IGNORECASE):
            sys.stderr.write(_MSG)
            return 2  # exit 2 → Claude Code blokuje tool call

    return 0


if __name__ == "__main__":
    sys.exit(main())
