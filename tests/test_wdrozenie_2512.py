"""Uwagi z przeglądu wdrożenia 25.12.2026 (G-infra-*)."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def _workflow(nazwa: str) -> dict:
    return yaml.safe_load((ROOT / ".github/workflows" / nazwa).read_text(encoding="utf-8"))


def _kroki(nazwa: str) -> dict[str, dict]:
    [job] = _workflow(nazwa)["jobs"].values()
    return {k.get("name", ""): k for k in job["steps"]}


def test_cd_sprawdza_baze_a_nie_sam_kod_http():
    assert ".auth.ok == true" in _kroki("cd.yml")["Verify deployment health"]["run"]


def test_cd_da_sie_uruchomic_recznie():
    # PyYAML czyta klucz `on` jako True
    assert "workflow_dispatch" in _workflow("cd.yml")[True]


@pytest.mark.parametrize("plik", ["cd.yml", "cd-jobs.yml"])
def test_reczne_wdrozenie_tylko_z_main_i_przed_logowaniem_do_gcp(plik):
    kroki = _kroki(plik)
    nazwy = list(kroki)
    krok = kroki["Ręczne wdrożenie tylko z main"]
    assert "compare/main..." in krok["run"] and "exit 1" in krok["run"]
    assert nazwy.index(krok["name"]) < nazwy.index("Authenticate to GCP")


@pytest.mark.parametrize("krok", ["Pin jobs to the built digest",
                                  "Verify both jobs point at the new digest"])
def test_stare_uruchomienie_nie_cofa_jobow(krok):
    assert _kroki("cd-jobs.yml")[krok]["if"] == "steps.glowa.outputs.aktualny != 'false'"


def test_nowe_dane_sa_sprawdzone_przed_otwarciem_pr():
    nazwy = list(_kroki("dataset_refresh.yml"))
    assert nazwy.index("Sprawdź nowe dane") < nazwy.index("Open PR with refreshed dataset")


def test_migracje_przed_pierwszym_odczytem_bazy():
    kod = (ROOT / "src/footstats/daily_agent.py").read_text(encoding="utf-8")
    main = kod[kod.index("\ndef main("):]
    assert main.index("run_migrations()") < main.index("_zbierz_migawke_kursow(")
    assert main.index("run_migrations()") < main.index("resolve_admin_user_id()")


# ── kopia bazy ──────────────────────────────────────────────────────────────

_BASH = shutil.which("bash")


@pytest.mark.skipif(os.name == "nt" or not _BASH, reason="skrypt działa na runnerze z Linuksem")
@pytest.mark.parametrize("zrzut, kod, wyslano", [
    ("echo dane; echo '-- PostgreSQL database dump complete'", 0, True),
    ("echo dane", 1, False),                 # urwany zrzut
    ("exit 1", 1, False),                    # brak połączenia
])
def test_do_gcs_trafia_tylko_kompletny_zrzut(tmp_path, zrzut, kod, wyslano):
    for nazwa, tresc in {"pg_dump": f'[ "$1" = --version ] && exit 0\n{zrzut}',
                         "gcloud": f'echo "$@" >> "{tmp_path}/gcloud.log"',
                         "ls": "exit 1"}.items():
        plik = tmp_path / nazwa
        plik.write_text(f"#!/usr/bin/env bash\n{tresc}\n", encoding="utf-8")
        plik.chmod(0o755)
    wynik = subprocess.run(
        [_BASH, str(ROOT / "scripts/backup_db.sh")], capture_output=True, text=True,
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}",
             "BUCKET_NAME": "test", "DATABASE_URL": "postgresql://u:p@localhost/test"},
    )
    assert wynik.returncode == kod, wynik.stdout + wynik.stderr
    assert (tmp_path / "gcloud.log").exists() is wyslano
