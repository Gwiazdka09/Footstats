"""FootStats API — app factory with auth, CORS, rate limiting, and timeout."""
import asyncio
import json
import logging
import os
import time
import uuid
from pathlib import Path

import sentry_sdk
from dotenv import load_dotenv
from fastapi import FastAPI, Request, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
# limiter wydzielony do api.limiter (współdzielony z routerami); re-eksport tutaj,
# bo testy/conftest robią `from footstats.api.main import limiter`.
from footstats.api.limiter import limiter
from starlette.middleware.base import BaseHTTPMiddleware

from footstats.core.logging_config import request_id_var, skonfiguruj_logi_json

load_dotenv()

_sentry_dsn = os.environ.get("SENTRY_DSN", "")
if _sentry_dsn and _sentry_dsn.startswith("https://"):
    try:
        sentry_sdk.init(
            dsn=_sentry_dsn,
            traces_sample_rate=0.1,
            environment=os.environ.get("ENV", "production"),
        )
    except Exception:  # noqa: BLE001 — Sentry nie może blokować startu (RQ fork crash na Windows)
        # np. lokalnie na Windows: integracja RQ wywala sie na multiprocessing fork context
        logging.getLogger(__name__).warning("Sentry init nieudane — kontynuuje bez monitoringu", exc_info=True)


class _RequestIDMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        rid = request.headers.get("X-Request-ID") or str(uuid.uuid4())[:8]
        request_id_var.set(rid)
        response = await call_next(request)
        response.headers["X-Request-ID"] = rid
        return response


# Endpointy wywołujące zewnętrzne API wynikowe (API-Football/FlashScore) - potrzebują więcej czasu.
# `/api/cron/settle-manual` dołączył 2026-08-24 wraz z D5 (`MANUAL_SETTLE_EXTERNAL`):
# do tego dnia czytał wyłącznie naszą bazę i mieścił się w 10 s. Po włączeniu flagi
# pierwsze wywołanie na produkcji wróciło 504 z tego właśnie middleware — a dla
# Cloud Schedulera (attemptDeadline 180 s) wygląda to jak awaria endpointu i idzie w retry.
# `/api/admin/opis-meczu` dołączył 2026-10-25: pierwsze żądanie po starcie instancji
# ładuje zbiór historyczny (~18 s) + Groq, więc w 10 s wracało 504 „Request timeout”.
# `/api/analyses/matches` dołączył 2026-10-25 razem z paginacją Bzzoiro: kilka stron
# /predictions/ + 4 zapytania do DB na każdą z ~35 kart (dziś i jutro) nie mieści się
# pewnie w 10 s, a 504 wygląda w GUI jak brak meczów.
_LONG_RUNNING_PATHS = {"/api/coupons/settle", "/api/cron/settle", "/api/cron/draft",
                       "/api/cron/settle-manual", "/api/admin/opis-meczu",
                       "/api/analyses/matches",
                       # Kilka stron Bzzoiro na zimnym starcie nie mieści się w 10 s.
                       "/api/matches/today", "/api/coupons/daily-proposals",
                       # Rzadko trwa >10 s → 504 → fałszywy alarm Schedulera
                       # DEADLINE_EXCEEDED (11.10, 20.10, 4.11).
                       "/api/cron/raport-dzienny"}
# 170 s: tuż pod deadline Schedulera (180 s). Przy 120 s draft z 18-20.12 dostał trzy
# razy 504, a wątek kończył zapis kuponów dopiero przy następnym żądaniu (2,5 h później).
_LONG_RUNNING_TIMEOUT = 170.0


class _TimeoutMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, timeout: float = 10.0) -> None:
        super().__init__(app)
        self.timeout = timeout

    async def dispatch(self, request: Request, call_next):
        timeout = _LONG_RUNNING_TIMEOUT if request.url.path in _LONG_RUNNING_PATHS else self.timeout
        try:
            return await asyncio.wait_for(call_next(request), timeout=timeout)
        except asyncio.TimeoutError:
            # Klient dostaje 504, ale po stronie serwera nie zostawalo NIC —
            # nie dalo sie ustalic, ktory endpoint sie przeciaga ani jak czesto.
            logging.getLogger(__name__).warning(
                "Timeout %.0fs na %s %s — zwracam 504",
                timeout, request.method, request.url.path)
            return JSONResponse(
                {"detail": "Request timeout", "timeout_s": timeout},
                status_code=504,
            )


class _MetricsMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        from footstats.core.logging_config import metrics
        t0 = time.perf_counter()
        response = await call_next(request)
        dt = time.perf_counter() - t0
        metrics.record_request(request.url.path, response.status_code, dt)
        return response


skonfiguruj_logi_json()

from footstats.api.auth import router as auth_router
from footstats.api.routes.admin_opisy import router as admin_opisy_router
from footstats.api.routes.admin_users import router as admin_users_router
from footstats.api.routes.bankroll import router as bankroll_router
from footstats.api.routes.coupons import router as coupons_router
from footstats.api.routes.model_stats import router as model_stats_router
from footstats.api.routes.settings import router as settings_router
from footstats.api.routes.status import router as status_router
from footstats.api.routes.terminarz import router as terminarz_router
from footstats.api.routes.user_stats import router as user_stats_router
from footstats.api.routes.analyses import router as analyses_router

def _init_db() -> None:
    """Tabele bazowe. DDL siedzi w `footstats.db.schema` — jedyne zrodlo.

    Wczesniej ta funkcja miala wlasna kopie schematu, a `core/backtest.init_db()`
    druga, ROZNA (patrz naglowek `db/schema.py`). Obie pisaly do tej samej bazy.
    """
    from footstats.db.schema import utworz_schemat_bazowy
    from footstats.utils.db import connect

    with connect() as conn:
        utworz_schemat_bazowy(conn)

import logging as _logging

import psycopg2 as _psycopg2

try:
    _init_db()
    from footstats.db.migrations import run_migrations, seed_admin_user
    run_migrations()
    seed_admin_user()
except (OSError, ValueError, ImportError, RuntimeError, _psycopg2.Error) as _db_err:
    # psycopg2.Error: martwa/niedostępna DB (Neon quota-block 18-20.07) nie może
    # wywalać importu — init jest best-effort, endpointy zgłoszą błąd per-request.
    _logging.getLogger(__name__).error("DB init failed: %s", _db_err, exc_info=True)

# BEZPIECZEŃSTWO: /docs, /redoc, /openapi.json ujawniają pełny schemat API
# (wszystkie endpointy + modele). W produkcji (ENV=production, domyślnie) wyłączone;
# włączone tylko w dev (ENV=dev/development/local). MCP używa app.openapi() wewnętrznie.
_ENV = os.environ.get("ENV", "production").lower()
_DOCS_ENABLED = _ENV in ("dev", "development", "local", "test")
app = FastAPI(
    title="FootStats API",
    version="2.0",
    docs_url="/docs" if _DOCS_ENABLED else None,
    redoc_url="/redoc" if _DOCS_ENABLED else None,
    openapi_url="/openapi.json" if _DOCS_ENABLED else None,
)

app.state.limiter = limiter
# Starlette deklaruje handler jako przyjmujacy `Exception`, a slowapi dostarcza
# wezszy, na `RateLimitExceeded`. W runtime jest poprawnie (Starlette woła go
# WYLACZNIE dla zarejestrowanego typu), ale sygnatura jest kontrawariantna
# i mypy slusznie to widzi. Wyciszamy PUNKTOWO, z podanym kodem bledu.
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)  # type: ignore[arg-type]
app.add_middleware(SlowAPIMiddleware)
app.add_middleware(_MetricsMiddleware)
app.add_middleware(_TimeoutMiddleware, timeout=10.0)
app.add_middleware(_RequestIDMiddleware)

_raw_origins = os.environ.get("ALLOWED_ORIGINS", "http://localhost:5173,http://localhost:3000")
_origins = [o.strip() for o in _raw_origins.split(",") if o.strip()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# B5 — Content-Security-Policy. Reszta nagłówków była od dawna, tego brakowało.
#
# To NIE jest polityka dla samego JSON-a: `Dockerfile.api` buduje front (stage
# `gui-build`) i kopiuje `gui/dist`, więc Cloud Run oddaje żywy SPA na `/`, `/app`
# i `/preview`, do tego `/polityka-prywatnosci`, `/manifest.json` i `/sw.js`.
#
# STYLE — rozdzielone 23.08, bo pełne `style-src 'unsafe-inline'` nie broniło niczego.
# Front używa atrybutów `style={{...}}` — **79 wystąpień w 8 plikach** (F9 twierdziło,
# że w trzech; policzone). Usunięcie ich wszystkich to duża zmiana z ryzykiem regresji
# wizualnej, a `style-src-elem` / `style-src-attr` daje realny zysk od razu:
# wstrzyknięty `<style>` jest blokowany, atrybuty Reacta działają dalej.
# Zweryfikowane w przeglądarce kontrolą pozytywną — wstrzyknięcie `<style>` z czerwonym
# tłem NIE zmieniło tła strony.
#
# `script-src` celowo BEZ `'unsafe-inline'`: zbudowany pakiet nie ma ani jednego
# skryptu inline (sprawdzone w `dist/index.html`), więc nie ma czego dopuszczać,
# a to jedyny człon realnie broniący przed XSS.
#
# Google Fonts jako jedyne zewnętrzne pochodzenie — `gui/src/index.css` zaczyna
# się od `@import url('https://fonts.googleapis.com/...')`.
_CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self'",
    # `style-src` zostaje jako ZAPASOWY: Firefox nie zna `style-src-elem/attr`
    # i spada właśnie na niego. Tam `'unsafe-inline'` dalej obowiązuje.
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
    # Rozdzielenie daje realny zysk bez ruszania 79 stylów inline w 8 plikach:
    # wstrzyknięty `<style>` jest blokowany, a atrybuty `style={{...}}` Reacta
    # dalej działają. Sprawdzone: nic w `gui/src` nie tworzy elementu `<style>`
    # w czasie działania, więc zacisk niczego nie psuje.
    "style-src-elem 'self' https://fonts.googleapis.com",
    "style-src-attr 'unsafe-inline'",
    "font-src 'self' https://fonts.gstatic.com",
    "img-src 'self' data:",
    "connect-src 'self'",
    "frame-ancestors 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "object-src 'none'",
    # BEZ TEGO TRYB RAPORTUJĄCY NIE RAPORTUJE. Do 24.09.2026 polityka jechała
    # jako `Report-Only` bez adresu raportu, czyli naruszenie trafiało wyłącznie
    # do konsoli użytkownika. Uzasadnienie trybu („nie mamy jeszcze ani jednego
    # pomiaru naruszeń") nie mogło się więc nigdy spełnić — polityka nic nie
    # blokowała i nic nie mierzyła.
    "report-uri /api/csp-report",
])

# DOMYŚLNIE WYMUSZANIE (od 2026-11-06). Pomiar przed zmianą: 14 dni raportów
# z `/api/csp-report` — wyłącznie podglądy Vercela (pasek narzędzi wstawia
# `<style>`), zero naruszeń z produkcji. Wycofanie BEZ nowego obrazu:
# `CSP_ENFORCE=0` na usłudze Cloud Run — wtedy wraca `Report-Only`.
_CSP_ENFORCE = os.environ.get("CSP_ENFORCE", "1").strip() in ("1", "true", "True")


@app.middleware("http")
async def _security_headers(request: Request, call_next):
    """Nagłówki bezpieczeństwa (OWASP API8 — Security Misconfiguration).

    Chroni przed MIME-sniffingiem, clickjackingiem i wyciekiem referrera.
    HSTS wymusza HTTPS w przeglądarce (efekt tylko po HTTPS — Cloud Run/Vercel).
    """
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault(
        "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
    )
    # Treść polityki jest IDENTYCZNA w obu trybach — inaczej raporty z trybu
    # `Report-Only` nie mówiłyby nic o tym, co stanie się po wymuszeniu.
    naglowek = ("Content-Security-Policy" if _CSP_ENFORCE
                else "Content-Security-Policy-Report-Only")
    response.headers.setdefault(naglowek, _CSP)
    return response


app.include_router(auth_router)
app.include_router(admin_users_router)
app.include_router(status_router)
app.include_router(bankroll_router)
app.include_router(settings_router)
app.include_router(coupons_router)
app.include_router(model_stats_router)
app.include_router(admin_opisy_router)
app.include_router(analyses_router)
app.include_router(user_stats_router)
app.include_router(terminarz_router)


@app.api_route("/health", methods=["GET", "HEAD"], tags=["ops"])
def health() -> dict:
    """Publiczny liveness/readiness probe.

    BEZPIECZEŃSTWO: NIE wystawia danych biznesowych (bankroll, accuracy, liczba
    userów, daty predykcji) — to publiczny endpoint bez auth. Zwraca tylko
    status + wersję + booleany zdrowia (DB osiągalna, agent żyje). Szczegóły
    operacyjne (bankroll/ROI/statystyki) za autoryzacją: GET /api/status.
    """
    from footstats import __version__
    from datetime import datetime, timedelta

    auth_ok: bool = False
    agent_ok: bool = False

    try:
        from footstats.utils.db import connect
        with connect() as _conn:
            row = _conn.execute(
                "SELECT COUNT(*) AS n FROM users WHERE is_active = TRUE"
            ).fetchone()
            n = (row["n"] if row else 0) if hasattr(row, "keys") else (row[0] if row else 0)
        auth_ok = n > 0
    except Exception as e:  # noqa: BLE001 — health must never return 5xx
        # UWAGA NA ZNACZENIE `False`: to NIE jest "brak aktywnych userow", tylko
        # "nie udalo sie sprawdzic". Kontrakt odpowiedzi zostaje bez zmian (nie
        # ruszam ksztaltu JSON-a, bo czyta go monitoring), ale log musi te dwa
        # stany rozroznic — inaczej awaria bazy wyglada jak pusta baza.
        logging.getLogger(__name__).warning(
            "health: nie moge sprawdzic userow (%s: %s) — `auth.ok=false` znaczy"
            " NIE WIADOMO, nie 'brak userow'", type(e).__name__, e)

    try:
        from footstats.utils.db import connect
        with connect() as _conn:
            row = _conn.execute(
                "SELECT MAX(created_at) AS last_pred FROM predictions"
            ).fetchone()
            last_pred = row["last_pred"] if row else None
            if last_pred:
                agent_ok = last_pred >= datetime.now() - timedelta(hours=26)
    except Exception as e:  # noqa: BLE001 — health must never return 5xx
        logging.getLogger(__name__).warning(
            "health: nie moge sprawdzic swiezosci predykcji (%s: %s) —"
            " `agent.ok=false` znaczy NIE WIADOMO, nie 'agent stoi'",
            type(e).__name__, e)

    return {
        "status": "ok",
        "version": __version__,
        "auth": {"ok": auth_ok},
        "agent": {"ok": agent_ok},
    }


@app.post("/api/csp-report", status_code=204, tags=["ops"], include_in_schema=False)
async def csp_report(request: Request):
    """Odbiornik naruszeń CSP (`report-uri`). Zawsze 204.

    PUBLICZNY Z KONIECZNOŚCI: raport wysyła przeglądarka odwiedzającego, bez
    żadnego tokenu. Stąd trzy zaciski przeciw zasypaniu logów Cloud Run:
    czytamy najwyżej 8 KB ciała, logujemy TRZY pola po 200 znaków, a globalny
    limiter (60/min per klient) obowiązuje jak na każdym innym endpoincie.

    ZAWSZE 204, NIGDY 4xx/5xx: to wejście dostanie kiedyś śmieci — od skanera,
    od starej przeglądarki, od pomyłki. 500 byłoby darmowym sygnałem „tu się
    coś wywraca", a 400 zachętą do dalszego szturchania. Raport, którego nie
    dało się odczytać, po prostu przepada.
    """
    log = logging.getLogger(__name__)
    try:
        surowe = (await request.body())[:8192]
        dane = json.loads(surowe or b"{}")
        raport = dane.get("csp-report", dane) if isinstance(dane, dict) else {}
        if not isinstance(raport, dict):
            raport = {}
        log.warning(
            "CSP naruszenie: dyrektywa=%s zablokowane=%s strona=%s",
            str(raport.get("violated-directive", "?"))[:200],
            str(raport.get("blocked-uri", "?"))[:200],
            str(raport.get("document-uri", "?"))[:200],
        )
    except (ValueError, TypeError, UnicodeDecodeError) as e:
        # Śmieciowy raport nie jest awarią — ale cisza tutaj ukryłaby, że
        # przeglądarki wysyłają format, którego nie umiemy odczytać.
        log.info("CSP raport nieczytelny (%s) — pomijam", type(e).__name__)
    return Response(status_code=204)


@app.get("/metrics", tags=["ops"])
def metrics_endpoint(x_metrics_token: str = Header(default="")):
    # BEZPIECZEŃSTWO: metryki Prometheus ujawniają wolumen ruchu i listę endpointów.
    #
    # DO 24.09.2026 bramka brzmiała „gdy token USTAWIONY — sprawdzaj", czyli brak
    # zmiennej = brak ochrony. Na produkcji `METRICS_TOKEN` nie jest ustawiony,
    # więc endpoint odpowiadał każdemu; nic nie wyciekało WYŁĄCZNIE dlatego, że
    # `prometheus_client` nie trafił do obrazu API i odpowiedź to `metrics-disabled`.
    # Ochroną była nieobecność biblioteki, nie decyzja — a zależność przechodnia
    # potrafi ją dołożyć bez niczyjej wiedzy.
    #
    # Teraz: na produkcji bez tokenu endpoint MILCZY (404 — nie ma powodu
    # potwierdzać, że istnieje). Dev/test zostają otwarte, bo tam metryki są
    # narzędziem pracy, a ruchu do podglądania nie ma.
    import hmac
    expected = os.getenv("METRICS_TOKEN", "")
    na_produkcji = os.environ.get("ENV", "production").lower() not in (
        "dev", "development", "local", "test")
    if na_produkcji and not expected:
        raise HTTPException(status_code=404, detail="Not Found")
    if expected and not hmac.compare_digest(x_metrics_token, expected):
        raise HTTPException(status_code=401, detail="Unauthorized")
    try:
        from prometheus_client import generate_latest, CONTENT_TYPE_LATEST
        from starlette.responses import Response
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
    except ImportError:
        # CISZA CELOWA: odpowiedz SAMA niesie powod ("prometheus_client not
        # installed"), wiec wolajacy dowiaduje sie wszystkiego. Log dublowalby
        # to przy kazdym scrape'ie monitoringu.
        return {"status": "metrics-disabled", "reason": "prometheus_client not installed"}


def _mcp_enabled() -> bool:
    """MCP (/mcp) montujemy TYLKO poza produkcją. Na prod to zbędna powierzchnia
    ataku i enumeracja schematu API bez wartości biznesowej (audyt 2026-07-27).
    Dev/test zostają, by dało się korzystać z narzędzi MCP lokalnie."""
    return os.environ.get("ENV", "").lower() != "production"


if _mcp_enabled():
    # MCP to opcjonalne narzędzie deweloperskie — jego awaria NIE MOŻE wywalić
    # importu całego API. `mcp` jest zależnością PRZECHODNIĄ fastapi-mcp i nic jej
    # nie trzymało: 2026-07-30 nowsze `mcp` zmieniło sygnaturę `Server.__init__`
    # (przyjmuje już tylko `name`), a fastapi-mcp 0.4.0 wołało `Server(name, desc)`
    # → TypeError przy imporcie → CI nie zebrało ANI JEDNEGO testu (10 collection
    # errors, suita w ogóle nie ruszyła). Wersje są teraz przypięte w pyproject,
    # ale ten guard zostaje, bo drift zdarzy się znowu.
    try:
        from fastapi_mcp import FastApiMCP as _FastApiMCP

        _mcp = _FastApiMCP(app)
        _mcp.mount_http()
    except (ImportError, TypeError, AttributeError, ValueError) as _e:
        # Logujemy głośno: brak /mcp to nie awaria produkcji, ale cisza tutaj
        # oznaczałaby, że narzędzie po prostu zniknęło i nikt nie wie dlaczego.
        logging.getLogger(__name__).warning(
            "MCP (/mcp) niezamontowane — niezgodna wersja zaleznosci: %s", _e
        )

# Pliki statyczne serwowane przez samo API (nie przez front).
#
# Powód 1 — CSP: `style-src-elem 'self'` blokuje wstrzyknięty `<style>`, więc bloki
# inline na stronach prawnych też odpadały (zmierzone: font spadał na Times New Roman).
# Styl mieszka teraz w `static/legal.css` i ładuje się jako zasób z własnego źródła.
#
# Powód 2 — manifest PWA od dawna wskazywał `/static/icon-192.png` i `/static/icon-512.png`,
# a ani ten katalog, ani montaż nie istniały: ikony zwracały 404. Montaż to naprawia;
# same pliki ikon to osobna sprawa (F4 — PWA jest napisane, ale nikt jej nie podłączył).
_static = Path(__file__).parent / "static"
if _static.exists():
    app.mount("/static", StaticFiles(directory=str(_static)), name="static")

_dist = Path(__file__).parent.parent / "gui" / "dist"

if _dist.exists():
    app.mount("/assets", StaticFiles(directory=str(_dist / "assets")), name="assets")

    @app.get("/")
    def root():
        return FileResponse(str(_dist / "index.html"), media_type="text/html")

    @app.get("/app")
    def serve_app():
        return FileResponse(str(_dist / "index.html"), media_type="text/html")

    @app.get("/preview")
    def serve_preview():
        return FileResponse(str(_dist / "index.html"), media_type="text/html")
else:
    @app.get("/")
    def root():
        return RedirectResponse(url="/preview")

    @app.get("/preview")
    def serve_preview():
        html_path = Path(__file__).parent / "preview.html"
        return FileResponse(html_path, media_type="text/html",
                            headers={"Cache-Control": "no-store"})


@app.get("/polityka-prywatnosci", tags=["legal"])
def privacy_policy():
    html_path = Path(__file__).parent / "polityka_prywatnosci.html"
    return FileResponse(html_path, media_type="text/html", headers={"Cache-Control": "no-store"})


@app.get("/regulamin", tags=["legal"])
def terms_of_service():
    html_path = Path(__file__).parent / "regulamin.html"
    return FileResponse(html_path, media_type="text/html", headers={"Cache-Control": "no-store"})


@app.get("/manifest.json", tags=["pwa"])
def pwa_manifest():
    from fastapi.responses import JSONResponse
    return JSONResponse({
        "name": "FootStats",
        "short_name": "FootStats",
        "description": "Kreator kuponów piłkarskich",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#0f172a",
        "theme_color": "#6366f1",
        "lang": "pl",
        "icons": [
            {"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png"},
            {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png"},
        ],
    })


@app.get("/sw.js", tags=["pwa"])
def service_worker():
    from fastapi.responses import Response
    js = """
const CACHE = 'footstats-v1';
const PRECACHE = ['/preview'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(PRECACHE)));
  self.skipWaiting();
});

self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(keys =>
    Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k)))
  ));
  self.clients.claim();
});

self.addEventListener('fetch', e => {
  if (e.request.method !== 'GET') return;
  if (e.request.url.includes('/api/')) return;
  e.respondWith(
    fetch(e.request).catch(() => caches.match(e.request))
  );
});
""".strip()
    return Response(js, media_type="application/javascript",
                    headers={"Cache-Control": "no-cache"})


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)  # nosec B104 — kontener (Cloud Run) wymaga 0.0.0.0
