"""Operator workflow: preflight, smoke, pipeline, review."""

from __future__ import annotations

import json
import logging
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from footstats.config import OPERATOR_STAWKA_A, OPERATOR_STAWKA_B
from footstats.operator.manifest import CAPABILITIES, Capability, iter_runnable
from footstats.operator.report import write_report
from footstats.operator.review import append_review_to_coupon, review_coupons
from footstats.operator.runner import (
    PROJECT_ROOT,
    RunResult,
    _env_z_pythonpath,
    _komenda,
    run_capability,
)
from footstats.operator.smoke_api import run_api_check
from footstats.utils.admin_user import BrakKontaAdmina, resolve_admin_user_id

log = logging.getLogger(__name__)

STATE_DIR = PROJECT_ROOT / "data" / "operator_state"
STATE_FILE = STATE_DIR / "latest.json"
LOG_FILE = PROJECT_ROOT / "data" / "logs" / "operator_agent.log"


class OperatorWorkflow:
    dry_run: bool = False  # domyslna wartosc takze dla obiektow z __new__
    _user_id: int | None = None

    @property
    def user_id(self) -> int:
        """Konto rozwiązywane dopiero przy użyciu: preflight ma działać także bez bazy."""
        if not self._user_id:
            self._user_id = resolve_admin_user_id()
        return self._user_id

    def __init__(self, user_id: int | None = None, dry_run: bool = False) -> None:
        self._user_id = user_id
        # dry_run: bez Telegrama i bez zapisu recenzji do bazy (G-cli-2). Wczesniej
        # --dry-run trafialo tylko do daily_agent, a operator i tak pisal i wysylal.
        self.dry_run = dry_run
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)

    def _save_state(self, phase: str, data: dict) -> None:
        try:
            uid = self.user_id
        except BrakKontaAdmina as e:
            # Preflight ma zapisac wynik takze wtedy, gdy baza lezy.
            log.warning("Stan operatora bez konta: %s", e)
            uid = None
        payload = {
            "phase": phase,
            "updated_at": datetime.now().isoformat(),
            "user_id": uid,
            **data,
        }
        STATE_FILE.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    # _load_state() usunieta 2026-07-30 — nikt jej nie wolal. _save_state zostaje:
    # STATE_FILE to jeden nadpisywany latest.json, czyli sygnalizator "co operator
    # robil ostatnio", a nie log do wznawiania. Wznawianie nigdy nie powstalo.

    def _notify(self, text: str) -> None:
        if self.dry_run:
            log.info("[dry-run] Telegram pominiety: %s", text[:200])
            return
        try:
            from footstats.utils.telegram_notify import send_message, telegram_dostepny

            if telegram_dostepny():
                send_message(text)
        except (ImportError, OSError, RuntimeError) as exc:
            log.warning("Telegram: %s", exc)

    def run_preflight(self) -> RunResult:
        cap = Capability(
            id="preflight",
            label="preflight_footstats",
            category="scripts",
            cmd=["python", "scripts/preflight_footstats.py"],
            timeout_s=120,
            critical=True,
        )
        return run_capability(cap)

    def run_smoke(self, pomin: frozenset[str] = frozenset()) -> list[RunResult]:
        results: list[RunResult] = []
        for cap in iter_runnable():
            if cap.id in pomin:
                continue
            if cap.api_check:
                results.append(run_api_check(cap.api_check, cap.id, cap.timeout_s))
            elif cap.cmd:
                results.append(run_capability(cap))
            else:
                results.append(
                    RunResult(cap.id, False, -1, 0.0, "", cap.skip_reason or "SKIP")
                )
        self._save_state(
            "smoke",
            {
                "smoke_ok": sum(1 for r in results if r.ok),
                "smoke_fail": sum(1 for r in results if not r.ok),
                "results": [r.to_dict() for r in results],
            },
        )
        return results

    def run_pipeline(self, dry_run: bool = False, skip_if_draft: bool = True) -> RunResult:
        from footstats.core.coupon_tracker import get_draft_today

        if skip_if_draft and get_draft_today(user_id=self.user_id):
            log.info("Draft exists today - skip pipeline")
            return RunResult("pipeline", True, 0, 0.0, "skipped: draft exists", "")

        cmd = [
            "python",
            "-m",
            "footstats.daily_agent",
            "--faza",
            "draft",
            "--stawka",
            str(OPERATOR_STAWKA_A),
            "--stawka-b",
            str(OPERATOR_STAWKA_B),
            "--waliduj",
        ]
        if dry_run:
            cmd.append("--dry-run")

        self._notify("Operator: start daily_agent draft")
        t0 = time.monotonic()
        try:
            # Ten sam interpreter i PYTHONPATH co run_capability (G-operator-4).
            proc = subprocess.run(
                _komenda(cmd),
                cwd=str(PROJECT_ROOT),
                env=_env_z_pythonpath(None),
                capture_output=True,
                text=True,
                timeout=3600,
            )
            duration = time.monotonic() - t0
            ok = proc.returncode == 0
            tail_out = (proc.stdout or "")[-800:]
            tail_err = (proc.stderr or "")[-800:]
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(f"\n--- pipeline {datetime.now().isoformat()} ---\n")
                f.write(proc.stdout or "")
                f.write(proc.stderr or "")
            self._save_state("pipeline", {"ok": ok, "exit_code": proc.returncode})
            if ok:
                self._notify("Operator: daily_agent draft OK")
            else:
                self._notify(f"Operator: daily_agent FAIL exit={proc.returncode}")
            return RunResult("pipeline", ok, proc.returncode, duration, tail_out, tail_err)
        except subprocess.TimeoutExpired:
            self._save_state("pipeline", {"ok": False, "exit_code": -9})
            self._notify("Operator: daily_agent TIMEOUT 3600s")
            return RunResult(
                "pipeline", False, -9, 3600.0, "", "Timeout 3600s", needs_cursor=True
            )

    def run_review(self, max_legs: int = 8, persist: bool = True) -> list[dict[str, Any]]:
        from footstats.core.coupon_tracker import get_active_coupons

        coupons = get_active_coupons(user_id=self.user_id)
        if not coupons:
            log.info("No active coupons for review")
            return []

        rows = [dict(c) if hasattr(c, "keys") else c for c in coupons]
        reviews = review_coupons(rows, max_legs=max_legs)
        if persist and not self.dry_run:
            for item in reviews:
                cid = item.get("coupon_id")
                # Blad Groqa nie trafia do coupons.groq_reasoning (G-operator-5).
                if cid and item.get("ai_ok", True):
                    append_review_to_coupon(
                        int(cid), item.get("ai_review", ""), self.user_id
                    )

        summary = "\n".join(
            f"Coupon #{r['coupon_id']}: {r['legs_count']} legs"
            for r in reviews
        )
        self._notify(f"Operator: coupon review\n{summary[:1500]}")
        self._save_state("review", {"count": len(reviews)})
        return reviews

    def run_full(
        self,
        skip_smoke: bool = False,
        dry_run_pipeline: bool = False,
    ) -> tuple[Path, Path]:
        self._notify("Operator: start FULL")
        smoke_results: list[RunResult] = []

        pf = self.run_preflight()
        smoke_results.append(pf)
        if not pf.ok:
            self._notify(f"Operator: preflight FAIL - {pf.stderr_tail[:400]}")

        if not skip_smoke:
            # preflight juz wyzej — bez drugiego przebiegu (G-operator-6).
            smoke_results.extend(self.run_smoke(pomin=frozenset({"scripts.preflight"})))

        # Zrodlo prawdy = flaga critical w manifest.py, nie reczna lista (G-operator-6).
        krytyczne = {"preflight"} | {c.id for c in CAPABILITIES if c.critical}
        critical_fail = any(
            not r.ok for r in smoke_results if r.capability_id in krytyczne
        )
        pipeline_result = None
        if not critical_fail:
            pipeline_result = self.run_pipeline(dry_run=dry_run_pipeline)
            smoke_results.append(pipeline_result)
        else:
            self._notify("Operator: skip pipeline - critical smoke fail")

        reviews: list[dict[str, Any]] = []
        if not critical_fail and (pipeline_result is None or pipeline_result.ok):
            reviews = self.run_review()

        extra = {"review": reviews}
        json_p, md_p = write_report("full", smoke_results, extra)
        self._notify(f"Operator: done. Report: {md_p.name}")
        return json_p, md_p
