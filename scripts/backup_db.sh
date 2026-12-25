#!/usr/bin/env bash
# Backup produkcyjnej bazy PostgreSQL -> GCS.
#
# Skrypt NIE zna dostawcy — bierze conn string z GC Secret Manager (DATABASE_URL)
# i zrzuca to, co tam stoi. Prod przeniósł się z Neona na Supabase 20.07.2026,
# a nazwy plików dalej mówiły "neon_", więc po samym GCS nie dało się stwierdzić,
# czyja to kopia. Stąd neutralny prefiks `prod_` i host wypisany w logu.
#
# Host, nie cały conn string: to ma być dowód tożsamości bazy, a nie kolejne
# miejsce, w którym hasło ląduje w publicznym logu GitHub Actions.
#
# Workflow jest uwierzytelniony do GCP przez WIF, więc bez nowego sekretu.
#
# Brak DATABASE_URL albo pg_dump = blad (kod 1). Do 24.12.2026 konczyl sie kodem 0,
# wiec dzien bez kopii swiecil w Actions na zielono.
set -uo pipefail

BUCKET="${BUCKET_NAME:?BUCKET_NAME env var required}"
SECRET_NAME="${DB_SECRET_NAME:-DATABASE_URL}"
TIMESTAMP=$(date -u +%Y%m%d_%H%M%S)
DEST="gs://${BUCKET}/backups/prod_${TIMESTAMP}.sql.gz"
LATEST="gs://${BUCKET}/backups/prod_latest.sql.gz"

# DATABASE_URL: najpierw env (gdyby ustawiony jako GH secret), inaczej Secret Manager.
DB_URL="${DATABASE_URL:-}"
if [[ -z "$DB_URL" ]]; then
  DB_URL=$(gcloud secrets versions access latest --secret="$SECRET_NAME" 2>/dev/null || true)
fi

if [[ -z "$DB_URL" ]]; then
  echo "::error::Brak DATABASE_URL (env i Secret Manager '$SECRET_NAME' puste) — BRAK BACKUPU. Sprawdź nazwę sekretu / uprawnienia WIF."
  exit 1
fi

# Sam host: wytnij wszystko do OSTATNIEGO "@" (user:hasło) i od pierwszego
# ":" / "/" / "?" dalej. Ostatniego, nie pierwszego: hasło z niezakodowanym "@"
# przy cięciu do pierwszego zostawiłoby w logu jego końcówkę.
DB_HOST=$(printf '%s' "$DB_URL" | sed -E 's#^.*@##; s#[:/?].*$##')
DB_HOST="${DB_HOST:-nieznany}"

# Neon = PG17. pg_wrapper (/usr/bin/pg_dump) bywa zawodny i bierze starszą wersję
# (server version mismatch). Wybierz NAJNOWSZY zainstalowany binarny pg_dump wprost.
PG_DUMP=$(ls -1 /usr/lib/postgresql/*/bin/pg_dump 2>/dev/null | sort -V | tail -1)
PG_DUMP="${PG_DUMP:-$(command -v pg_dump || true)}"
if [[ -z "$PG_DUMP" ]]; then
  echo "::error::pg_dump niedostępny w runnerze — BRAK BACKUPU. Dodaj krok instalacji postgresql-client."
  exit 1
fi
echo "Using pg_dump: $PG_DUMP ($("$PG_DUMP" --version))"

echo "Backing up $DB_HOST -> $DEST"
# --no-owner/--no-privileges: zrzut przenośny (restore na dowolne konto/rolę).
# Najpierw plik lokalny: strumień prosto do GCS zostawiał przy błędzie pg_dump
# 20-bajtowy, pusty gzip obok prawdziwych kopii.
PLIK=$(mktemp)
trap 'rm -f "$PLIK"' EXIT
if ! "$PG_DUMP" "$DB_URL" --no-owner --no-privileges | gzip > "$PLIK"; then
  echo "::error::pg_dump nieudany dla $DB_HOST — niczego nie wysłano."
  exit 1
fi
# Kompletny zrzut pg_dump kończy się tym znacznikiem.
# Bez `| grep -q`: kończy czytanie po trafieniu, a z pipefail SIGPIPE odrzuciłby dobrą kopię.
OGON=$(gzip -dc "$PLIK" | tail -n 20)
if [[ "$OGON" != *"PostgreSQL database dump complete"* ]]; then
  echo "::error::Zrzut z $DB_HOST jest niekompletny — niczego nie wysłano."
  exit 1
fi
if ! gcloud storage cp "$PLIK" "$DEST" || ! gcloud storage cp "$DEST" "$LATEST"; then
  echo "::error::Wysyłka kopii do GCS nieudana."
  exit 1
fi
echo "Backup complete: $DEST"
