# FootStats v3.4-stable
Lang: PL. Context: Soccer predictions (Poisson + RAG + LLM).

## Commands
- Run: `python -m footstats.<module>`
- Test: `pytest tests/ -v`
- API: Port 8000. Dashboard: `/preview`
- UI: `streamlit run src/footstats/dashboard.py`
- Brain: `python scripts/visualize_brain.py`

## Rules
- Autonomy: Python, pytest, git, files, subagents.
- ASK: `pip install`, `.env` changes, destructive ops (reset/force push/rm).
- Style: PEP8, Type hints, PL comments/logs.
- Pieniądze / regulamin / teksty marketingowe → najpierw `.claude/rules/wypuszczenie-pl.md`
  (zakaz afiliacji i obietnic skuteczności, limity działalności nierejestrowanej, braki L1-L4).
- **MODEL CZĘŚCIOWO ODMROŻONY (decyzja 2026-10-22, zastępuje zamrożenie z 2026-09-10).**
  Rozwój wolno prowadzić TYLKO dla 1X2, podwójnej szansy (1X/X2/12), Over/Under 0.5–4.5
  i BTTS — jedna zmiana na 1–2 tygodnie, reguła akceptacji zapisana przed pomiarem,
  revert gdy nie poprawia. Kolejność i zasady: `docs/superpowers/specs/2026-10-22-odmrozenie-modelu-design.md`.
  Pozostałe rynki zamrożone. Produktem dalej jest dziennik kuponów ludzi — nasze typy
  nie pokazują się w GUI poza kreatorem „Stwórz Kupon”; do kuponów liga trafia dopiero po pomiarze.
  Nowa kontrola poprawności = alarm końcowy w `core/alarmy_jakosci`, nie kolejny test jednostkowy.

## Współpraca z Gemini (Antigravity)
Ja (Claude) = główny programista. Gemini = druga perspektywa: recenzja + własne pomysły.
`docs/gemini_review.md` = tablica: znaleziska `G-<moduł>-<nr>` (OTWARTE) i pomysły `P-<moduł>-<nr>` (NOWY).
Na prośbę „sprawdź uwagi Gemini”: zweryfikuj każde OTWARTE w kodzie (skill receiving-code-review), ustaw
POTWIERDZONE / ODRZUCONE — powód z plik:linia / NAPRAWIONE — PR #nr. Pomysły oceń uczciwie, nie odrzucaj
z automatu: PRZYJĘTY — PR #nr / ODŁOŻONY / ODRZUCONY — dlaczego. Fix = gałąź + PR. Protokół: `GEMINI.md`.

## Subagent team (.claude/agents/)
Ja = orchestrator (sam planuję). Workflow feature: subagent-driven-development (plan→coder→reviewer, 2-stage review, branch+TDD+commit per task).
- `footstats-coder` (sonnet) — implementer 1 task, TDD, commit.
- `footstats-reviewer` (opus) — spec + quality review.
- `footstats-data-guard` (sonnet) — guard: prod Neon writes / Telegram spam / lookahead.
- `footstats-model-analyst` (opus) — walk-forward, kalibracja, A/B, λ (Poisson/Dixon-Coles); też cykliczny raport kalibracji BP-02 (`scripts/calibration_monitor.py`).
- `footstats-explorer` (haiku) — read-only lokalizator kodu (tani, oszczędza kontekst).
- `footstats-debugger` (opus) — root-cause hunt (np. live≪offline: Groq/settlement).
- `footstats-scribe` (sonnet) — kronikarz sesji: TODO→CHANGELOG, STATUS refresh, commit docs.
- `footstats-gui-verifier` (sonnet) — screenshot Playwright po zmianie GUI (desktop+mobile), checklist design-system.
- `footstats-test-medic` (sonnet) — pytest triage: naprawia testy (nie kod prod), zgłasza bugi prod.
- `footstats-ops-monitor` (sonnet) — daily: Cloud Run Jobs/Scheduler health (gcloud read-only), GREEN/AMBER/RED.
- `footstats-postmatch-analyst` (sonnet) — po zakończonych meczach: rozlicza (też kupony papierowe), tworzy wnioski pomeczowe, klastruje powtarzalne przyczyny błędów. Analizuje TRAFIONE tak samo jak nietrafione. Domyślnie `--dry`, zapis do prod `ai_feedback` tylko za zgodą.

## Architecture (Pointers)
- Structure: See `PROJECT_STRUCTURE.md`
- Core: `src/footstats/` (AI, Core, Scrapers)
- DB: prod = Supabase Postgres (`DATABASE_URL`); `data/footstats_backtest.db` (SQLite) tylko lokalnie/backtest
- Pipeline: Cloud Run Jobs (`footstats-final` 11:00 + `footstats-evening` 23:00, Cloud Scheduler). Lokalny `run_daily.bat` wyłączony — patrz `docs/cloud_migration.md`.

## Tech Stack
- Backend: FastAPI, Playwright (Scraping), Groq SDK (`openai/gpt-oss-120b`, reasoning; Llama 3.1 8B wycofana 22.08.2026).
- Frontend: Streamlit, vis-network (Brain Graph).
- Logic: Poisson, Kelly Criterion, RAG Feedback Loop (pętla zwrotna działa
  chronologicznie — wyszukiwanie **semantyczne** jest świadomie wyłączone na
  produkcji, bo `sentence-transformers` ciągnie torch; szczegóły i warunki
  powrotu w nagłówku `ai/rag_embeddings.py`).

## Design System (GUI - React/Tailwind v4)
Tokens in `src/footstats/gui/src/index.css` `:root` — reuse these, don't invent new colors.
- Colors: bg `--bg-deep` #0f172a / `--bg-darker` #020617. Accent: indigo `--accent-primary` #818cf8 + pink `--accent-secondary` #f472b6 — ONE accent pairing, no extra colors for emphasis.
- Text: `--text-main` #f8fafc (no pure white), `--text-muted` #94a3b8 for secondary/labels. No pure black/white text anywhere.
- Glass cards: `.glass-card` (blur+border+shadow, radius 16px) — primary container pattern. Prefer whitespace over hard borders/dividers.
- Buttons: `.btn-primary` (gradient accent) for primary actions; `.btn-see-all` style (subtle bg, muted text) for secondary.
- Type scale: keep limited — `h1/h2/h3`/`.brand` use Outfit font, body Inter. Differentiate hierarchy via font-weight/color (text-main vs text-muted), not extra sizes.
- Icons (lucide-react): standardize on 16px (inline/labels) or 20px (nav/headers) — avoid one-off 13/14/15/18px sizes.
- Spacing/radius: glass-card radius 16px, btn radius 8px — reuse, don't add new radii.

### Workflow rule
After ANY GUI layout/style change: verify visually via Playwright MCP screenshot (relevant view, desktop + mobile if layout-affecting) before reporting done.
