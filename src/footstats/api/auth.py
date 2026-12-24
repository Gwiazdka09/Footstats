"""JWT authentication for FootStats API — DB-backed multi-user."""
import logging
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

import bcrypt
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
# PyJWT, nie `python-jose`: ta druga ciagnela `ecdsa` z PYSEC-2026-1325, ktore
# CI musialo wyciszac przez `--ignore-vuln`. Wyciszona luka w bibliotece
# kryptograficznej to dlug rosnacy w ciszy — przy nastepnym CVE nikt nie odrozni
# "znane i zaakceptowane" od "nowe". PyJWT byl juz w obrazie jako zaleznosc
# przechodnia, wiec podmiana niczego nie doklada.
#
# `PyJWTError` to wspolna klasa bazowa wszystkich odrzucen (zly podpis, wygasly,
# smiec) — odpowiednik `JWTError` z jose. Bez niej czesc odrzucen uciekalaby
# jako 500 zamiast 401.
import jwt
from jwt import PyJWTError
from pydantic import BaseModel, field_validator

from footstats.api.limiter import limiter
from footstats.api.walidacja_konta import sprawdz_login, sprawdz_miesiac_urodzenia

_ALGORITHM = "HS256"
_EXPIRE_HOURS = 24
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_bearer = HTTPBearer(auto_error=False)

router = APIRouter(prefix="/api", tags=["auth"])
log = logging.getLogger(__name__)


class LoginRequest(BaseModel):
    username: str
    password: str


class RegisterRequest(BaseModel):
    username: str
    email: str
    password: str
    # Miesiąc i rok urodzenia ('RRRR-MM') — weryfikacja 18+ bez zbierania dnia.
    birth_ym: str
    # Zgoda na ranking typerów. Domyślnie NIE — musi być świadomym wyborem.
    leaderboard_opt_in: bool = False

    @field_validator("username")
    @classmethod
    def username_valid(cls, v: str) -> str:
        return sprawdz_login(v)

    @field_validator("birth_ym")
    @classmethod
    def birth_ym_valid(cls, v: str) -> str:
        return sprawdz_miesiac_urodzenia(v)

    @field_validator("email")
    @classmethod
    def email_valid(cls, v: str) -> str:
        v = v.strip().lower()
        if not _EMAIL_RE.match(v):
            raise ValueError("Nieprawidłowy adres e-mail")
        return v

    @field_validator("password")
    @classmethod
    def password_strong(cls, v: str) -> str:
        if len(v) < 8:
            raise ValueError("Hasło musi mieć min. 8 znaków")
        return v


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


def _secret() -> str:
    s = os.environ.get("JWT_SECRET", "")
    if not s:
        raise RuntimeError("JWT_SECRET env var not set")
    return s


def get_user_by_username(username: str) -> Optional[dict]:
    """Fetch active user from DB. Returns dict with id, username, password_hash, is_admin or None."""
    from footstats.utils.db import connect

    with connect() as conn:
        row = conn.execute(
            "SELECT id, username, password_hash, is_admin,"
            " COALESCE(token_version, 0) AS token_version,"
            " COALESCE(failed_attempts, 0) AS failed_attempts, locked_until FROM users"
            " WHERE username = ? AND is_active = TRUE",
            (username,),
        ).fetchone()
    return dict(row) if row else None


def get_user_by_email(email: str) -> Optional[dict]:
    """Fetch active user from DB by e-mail. Returns dict with id, username, password_hash, is_admin or None.

    Wielkość liter i spacje na brzegach nie mają znaczenia: telefon sam wpisuje
    `Jan@...`, a rejestracja zapisuje adres małymi literami.
    """
    from footstats.utils.db import connect

    with connect() as conn:
        row = conn.execute(
            "SELECT id, username, password_hash, is_admin,"
            " COALESCE(token_version, 0) AS token_version,"
            " COALESCE(failed_attempts, 0) AS failed_attempts, locked_until FROM users"
            " WHERE LOWER(email) = ? AND is_active = TRUE",
            (email.strip().lower(),),
        ).fetchone()
    return dict(row) if row else None


def _verify_password(plain: str, hashed: str) -> bool:
    """bcrypt.checkpw odporne na uszkodzony hash (np. seed placeholder 'changeme'
    z migracji na świeżej DB). Zły salt → ValueError; łapiemy i zwracamy False,
    inaczej logowanie kończy się 500 zamiast 401 (audyt 2026-07-27).

    `AttributeError` dołożone obronnie: schemat ma `password_hash TEXT NOT NULL`,
    więc None nie powinno tu trafić — ale gdyby trafiło (ręczna edycja bazy,
    nieudana migracja), `None.encode()` dałoby 500 zamiast 401, czyli dokładnie
    to, przed czym ten guard powstał.
    """
    try:
        return bcrypt.checkpw(plain.encode(), hashed.encode())
    except (ValueError, TypeError, AttributeError) as e:
        # DECYZJA: cisza tu ukrywała awarię — to nie jest "zwykłe złe hasło",
        # tylko uszkodzone DANE w bazie (zły hash, placeholder, None). Bez logu
        # nie da się odróżnić userów z zepsutym hashem od zwykłych pomyłek hasła.
        # Logujemy WYŁĄCZNIE typ wyjątku — plain/hashed to sekret (hasło/hash).
        log.warning("Weryfikacja hasla: uszkodzony hash w bazie (%s)", type(e).__name__)
        return False


# B7: BLOKADA KONTA PO SERII BLEDNYCH HASEL
#
# Po naprawie B2 limit na adres realnie dziala (wczesniej mial JEDNO wiadro dla
# calego swiata), ale nie broni przed rotacja adresow: botnet dostaje 10 prob na
# minute Z KAZDEGO adresu, a konto nie zamykalo sie nigdy.
BLOKADA_PROG = 5           # nieudanych prob, zanim konto sie zamknie
BLOKADA_BAZA_MINUTY = 1    # pierwsze okno
BLOKADA_CAP_MINUTY = 15    # sufit — patrz decyzja 2 nizej


def czas_blokady(nieudanych: int) -> int | None:
    """Ile minut konto ma byc zamkniete po `nieudanych` probach. None = otwarte.

    DECYZJA: okno ROSNIE WYKLADNICZO i ma SUFIT, zamiast byc stale albo trwale.
      * stale okno daje napastnikowi stala przepustowosc zgadywania;
      * trwala blokada zamienia luke na inna — znajac czyjs login, mozna go
        zamknac na stale kilkoma blednymi probami.
    Rosnace okno tnie zgadywanie do kilku prob na godzine, a prawdziwemu
    uzytkownikowi kaze czekac minute, nie wiecznie. KOSZT ZOSTAJE: napastnik
    nadal potrafi komus utrudnic logowanie. Swiadomie — to tansze niz obie
    alternatywy.
    """
    if nieudanych < BLOKADA_PROG:
        return None
    krok = nieudanych - BLOKADA_PROG
    return min(BLOKADA_BAZA_MINUTY * (2 ** krok), BLOKADA_CAP_MINUTY)


def konto_zablokowane(user: dict) -> bool:
    """Czy konto jest teraz zamkniete. Konta sprzed migracji 15 nie maja tych pol."""
    do_kiedy = user.get("locked_until")
    if not do_kiedy:
        return False
    if isinstance(do_kiedy, str):
        try:
            do_kiedy = datetime.fromisoformat(do_kiedy)
        except ValueError as e:
            # DECYZJA: nieparsowalna wartosc traktujemy jak "nie zablokowane"
            # (fail-open, spojnie z reszta B7 przy awarii bazy) — ale to CICHO
            # wylaczalo ochrone przed zgadywaniem hasla dla TEGO konta. Logujemy
            # id konta i tresc bledu (zawiera samą wadliwą datę, nie hasło/hash
            # — `user` ma tez password_hash, ktorego tu celowo NIE logujemy).
            log.warning("konto_zablokowane: nieparsowalny locked_until dla uid=%s: %s",
                        user.get("id"), e)
            return False
    if do_kiedy.tzinfo is None:
        do_kiedy = do_kiedy.replace(tzinfo=timezone.utc)
    return do_kiedy > datetime.now(timezone.utc)


def _zapisz_bledne_logowanie(user_id: int, nieudanych: int) -> None:
    """Podbija licznik i — po przekroczeniu progu — zamyka konto na czas okna."""
    import psycopg2

    from footstats.utils.db import connect

    minuty = czas_blokady(nieudanych)
    do_kiedy = (datetime.now(timezone.utc) + timedelta(minutes=minuty)) if minuty else None
    try:
        with connect() as conn:
            conn.execute(
                "UPDATE users SET failed_attempts = ?, locked_until = ? WHERE id = ?",
                (int(nieudanych), do_kiedy, int(user_id)),
            )
    # Licznik nie moze zablokowac logowania: awaria bazy (psycopg2.Error) ani brak
    # DATABASE_URL (RuntimeError z _get_pool) nie moga zamienic zlego hasla w 500.
    # Wezsze niz `Exception` swiadomie — blad w NASZYM kodzie ma tu krzyczec.
    except (psycopg2.Error, RuntimeError) as e:
        log.warning("Nie udalo sie zapisac nieudanej proby dla uid=%s: %s", user_id, e)
    if minuty:
        log.warning("Konto uid=%s zamkniete na %d min po %d nieudanych probach",
                    user_id, minuty, nieudanych)


def _wyczysc_bledne_logowania(user_id: int) -> None:
    """Zerowanie po udanym logowaniu — bez tego konto zamyka sie po kilku
    pomylkach rozlozonych na tygodnie."""
    import psycopg2

    from footstats.utils.db import connect

    try:
        with connect() as conn:
            conn.execute(
                "UPDATE users SET failed_attempts = 0, locked_until = NULL WHERE id = ?",
                (int(user_id),),
            )
    # Jak wyzej: udane logowanie nie moze przepasc przez awarie zapisu licznika.
    except (psycopg2.Error, RuntimeError) as e:
        log.warning("Nie udalo sie wyzerowac licznika prob dla uid=%s: %s", user_id, e)


def _make_token(username: str, user_id: int, is_admin: bool = False,
                token_version: int = 0) -> str:
    # `tv` pozwala uniewaznic wszystkie wydane tokeny jednym UPDATE-em.
    # Bez tego zmiana hasla nie odbierala dostepu napastnikowi przez 24h.
    exp = datetime.now(timezone.utc) + timedelta(hours=_EXPIRE_HOURS)
    return jwt.encode(
        {"sub": username, "uid": user_id, "adm": is_admin,
         "tv": int(token_version), "exp": exp},
        _secret(),
        algorithm=_ALGORITHM,
    )


@router.post("/auth/login", response_model=TokenResponse)
@limiter.limit("10/minute")
def login(request: Request, req: LoginRequest) -> TokenResponse:
    # Twardy limit przeciw brute-force/credential-stuffing (OWASP API2).
    user = get_user_by_username(req.username)
    if not user and "@" in req.username:
        user = get_user_by_email(req.username)
    if not user:
        # Nieistniejace konto: nie ma czego blokowac, a zapis licznika dla kazdej
        # zmyslonej nazwy bylby wektorem zasmiecania bazy.
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")

    # B7, DECYZJA: zablokowane konto NIE SPRAWDZA HASLA i odpowiada dokladnie tak
    # samo jak przy zlym hasle. Kuszace jest powiedziec "konto zablokowane" — ale
    # zeby wiedziec, komu to powiedziec, trzeba najpierw zweryfikowac haslo, a to
    # odtwarza wyrocznie: napastnik dalej testuje hasla, tylko wolniej, i poznaje
    # trafione po tresci odpowiedzi. Blokada, ktora sprawdza haslo, nie jest blokada.
    if konto_zablokowane(user):
        log.warning("Logowanie na zamkniete konto uid=%s — odrzucone bez sprawdzania hasla",
                    user.get("id"))
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")

    if not _verify_password(req.password, user["password_hash"]):
        _zapisz_bledne_logowanie(user["id"], int(user.get("failed_attempts") or 0) + 1)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")

    if user.get("failed_attempts"):
        _wyczysc_bledne_logowania(user["id"])
    return TokenResponse(
        access_token=_make_token(user["username"], user["id"],
                                 bool(user.get("is_admin", False)),
                                 int(user.get("token_version") or 0))
    )


@router.post("/auth/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
@limiter.limit("5/minute")
def register(request: Request, req: RegisterRequest) -> TokenResponse:
    # Limit przeciw masowemu zakładaniu kont / spamowi e-mail (OWASP API2/API4).
    import psycopg2
    from footstats.utils.db import connect

    hashed = bcrypt.hashpw(req.password.encode(), bcrypt.gensalt()).decode()
    try:
        with connect() as conn:
            row = conn.execute(
                "INSERT INTO users (username, email, password_hash, is_admin, is_active,"
                " birth_ym, leaderboard_opt_in)"
                " VALUES (?, ?, ?, FALSE, TRUE, ?, ?)"
                " RETURNING id, username",
                (req.username, req.email, hashed, req.birth_ym, req.leaderboard_opt_in),
            ).fetchone()
    except psycopg2.errors.UniqueViolation:
        raise HTTPException(status_code=409, detail="Login lub e-mail jest już zajęty")

    try:
        from footstats.config import AGENT_BANKROLL
        with connect() as conn:
            conn.execute(
                "INSERT INTO bankroll_state (user_id, balance, updated_at)"
                " VALUES (?, ?, ?) ON CONFLICT (user_id) DO NOTHING",
                (row["id"], AGENT_BANKROLL, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
            )
    except psycopg2.Error as e:
        # DECYZJA: rejestracja MA się udać mimo awarii tego zapisu (konto już
        # istnieje w `users`) — ale bez logu user zostaje BEZ startowego salda
        # i nikt się o tym nie dowie aż do reklamacji "gdzie moje środki".
        log.warning("register: nie udało się zainicjować bankroll_state dla uid=%s: %s",
                    row["id"], e)

    # Email powitalny (Resend) — nie może blokować rejestracji (graceful).
    # send_welcome_email sam łapie błędy sieci/HTTP; tu łapiemy import/nieoczekiwane.
    # DECYZJA: cisza jest tu świadoma, nie przeoczeniem — rejestracja NIE MOŻE
    # zależeć od maila powitalnego. Mimo to zostaje log.debug (nie warning), żeby
    # rzadka awaria (brak modułu, literówka importu) była widoczna, a nie znikała
    # bez śladu — typ wyjątku tylko, treść może nieść e-mail/dane z payloadu.
    try:
        from footstats.utils.mailer import send_welcome_email
        send_welcome_email(req.email, req.username)
    except (ImportError, OSError, RuntimeError, ValueError) as e:
        log.debug("register: powitalny e-mail nie wysłany dla uid=%s (best-effort): %s",
                  row["id"], type(e).__name__)

    return TokenResponse(access_token=_make_token(row["username"], row["id"], False))


def stan_sesji(user_id: int) -> dict | None:
    """Stan konta pod katem waznosci sesji, albo `None` gdy nie da sie sprawdzic.

    Zwraca `{"wersja": int | None, "aktywne": bool, "admin": bool}`.

    Rozroznienie trzech przypadkow jest tu istotne i kazdy znaczy co innego:

    * **wyjatek** (baza padla, brak migracji) → `None` → wolajacy PRZEPUSZCZA token.
    * **brak wiersza** (konto usuniete albo zanonimizowane) → `aktywne=False`
      → wolajacy ODRZUCA. Pierwsza wersja zwracala tu `None`, czyli traktowala
      usuniete konto jak awarie bazy i wpuszczala jego token. Wlasna dziura,
      wprowadzona przy naprawie B1.
    * **wiersz** → porownanie wersji i flagi `is_active`.
    """
    from footstats.utils.db import connect

    # CALY odczyt w try — razem z wyciagnieciem pol. Wersja z `return` poza blokiem
    # dawala 500 na KAZDYM uwierzytelnionym zadaniu, gdy wiersz nie mial oczekiwanej
    # kolumny (dryf schematu, baza bez migracji 14). Zlapane przez `test_auth_konto`.
    try:
        with connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(token_version, 0) AS wersja, is_active,"
                " COALESCE(is_admin, FALSE) AS is_admin"
                " FROM users WHERE id = ?",
                (int(user_id),),
            ).fetchone()
        if not row:
            return {"wersja": None, "aktywne": False, "admin": False}
        dane = dict(row)
        wersja = dane.get("wersja")
        return {
            "wersja": None if wersja is None else int(wersja),
            "aktywne": bool(dane.get("is_active", True)),
            # `admin` czytamy z bazy, bo claim w tokenie zyje 24h i odebranie
            # uprawnien nie mialoby skutku do konca doby (audyt 24.09.2026).
            "admin": bool(dane.get("is_admin", False)),
        }
    except Exception as e:                                   # noqa: BLE001
        log.warning("Nie udalo sie sprawdzic stanu sesji dla uid=%s: %s", user_id, e)
        return None


def _uniewaznij_sesje(conn, user_id: int) -> None:
    """Podbija `token_version` — wszystkie wydane dotad tokeny przestaja dzialac."""
    conn.execute(
        "UPDATE users SET token_version = COALESCE(token_version, 0) + 1 WHERE id = ?",
        (int(user_id),),
    )


def _sprawdz_wersje(payload: dict, user_id: int) -> None:
    """Odrzuca token wydany przed uniewaznieniem sesji.

    Bez tego zmiana hasla NIE odbierala dostepu: token zyje 24h i jest bezstanowy,
    wiec po przejeciu konta zmiana hasla nic nie dawala napastnikowi do konca doby.

    Dwie swiadome decyzje:

    * **Brak `tv` w tokenie = wersja 0.** Tokeny wydane przed ta zmiana nie maja
      tego claimu; traktowanie ich jako niewazne wylogowaloby wszystkich przy
      wdrozeniu. Kolumna startuje od 0, wiec stare tokeny dzialaja dalej,
      a uniewaznianie dziala od pierwszego podbicia.
    * **Blad bazy przepuszcza token** (fail-open) z ostrzezeniem w logach.
      Podpis jest juz zweryfikowany, a przy niedostepnej bazie i tak zaden
      endpoint nie zwroci danych — wiec nie otwiera to nowej drogi wejscia,
      a fail-closed wylogowywalby wszystkich przy kazdym zakrztuszeniu bazy.

    Przy okazji domyka luke, ktorej `require_auth` nie mialo wczesniej wcale:
    token konta **dezaktywowanego lub usunietego** przestaje dzialac od razu.
    Dotad sam strażnik go przepuszczal, a odsiew zalezal od tego, czy konkretny
    endpoint sam sprawdzi `is_active`.
    """
    stan = stan_sesji(user_id)
    if stan is None:
        return                                   # nie da sie sprawdzic → przepuszczamy
    if not stan["aktywne"]:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Konto nieaktywne",
        )
    if stan["wersja"] is not None and int(payload.get("tv", 0)) != stan["wersja"]:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sesja wygasla — zaloguj sie ponownie",
        )


def require_auth(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> int:
    """Validate JWT and return user_id (int)."""
    if credentials is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing token")
    try:
        payload = jwt.decode(credentials.credentials, _secret(), algorithms=[_ALGORITHM])
        user_id: int | None = payload.get("uid")
        if not user_id:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token — re-login required")
    except PyJWTError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")
    _sprawdz_wersje(payload, int(user_id))
    return int(user_id)


def require_admin(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> int:
    """Validate JWT and assert is_admin=True. Returns user_id (int)."""
    if credentials is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing token")
    try:
        payload = jwt.decode(credentials.credentials, _secret(), algorithms=[_ALGORITHM])
        user_id: int | None = payload.get("uid")
        if not user_id:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token — re-login required")
        if not payload.get("adm", False):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required")
    except PyJWTError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")
    _sprawdz_wersje(payload, int(user_id))

    # CLAIM TO DEKLARACJA, BAZA TO PRAWDA. Do 24.09.2026 wystarczal claim `adm`,
    # wiec `UPDATE users SET is_admin = FALSE` nie odbieral dostepu do konca doby
    # — a to jest dokladnie ta czynnosc, ktora wykonuje sie PO incydencie.
    #
    # AWARIA ODCZYTU PRZEPUSZCZA (jak w `_sprawdz_wersje`): przy niedostepnej bazie
    # KAZDY endpoint administracyjny i tak nic nie zwroci, bo wszystkie czytaja
    # baze — fail-closed nie zamykalby wiec zadnej realnej drogi, a wywracalby
    # panel przy kazdym zakrztuszeniu poolera. Odrzucamy tylko wtedy, gdy baza
    # mowi WPROST, ze to nie admin.
    stan = stan_sesji(int(user_id))
    if stan is not None and not stan.get("admin", False):
        log.warning("require_admin: uid=%s ma claim adm, ale baza mowi is_admin=false"
                    " — odrzucone", user_id)
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required")
    if stan is None:
        log.warning("require_admin: uid=%s — nie udalo sie potwierdzic is_admin w bazie,"
                    " przepuszczam na podstawie claimu", user_id)
    return int(user_id)


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


@router.post("/auth/change-password", status_code=status.HTTP_200_OK)
def change_password(req: ChangePasswordRequest, user_id: int = Depends(require_auth)):
    if len(req.new_password) < 8:
        raise HTTPException(status_code=400, detail="Nowe hasło min. 8 znaków")
    from footstats.utils.db import connect
    with connect() as conn:
        row = conn.execute(
            "SELECT password_hash FROM users WHERE id = ? AND is_active = TRUE", (user_id,)
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Użytkownik nie znaleziony")
    # 403, nie 401: sesja jest ważna. Na 401 GUI wylogowuje, więc literówka w haśle
    # wyrzucała z aplikacji bez komunikatu.
    if not _verify_password(req.current_password, row["password_hash"]):
        raise HTTPException(status_code=403, detail="Nieprawidłowe aktualne hasło")
    new_hash = bcrypt.hashpw(req.new_password.encode(), bcrypt.gensalt()).decode()
    with connect() as conn:
        conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (new_hash, user_id))
        _uniewaznij_sesje(conn, user_id)
        dane = conn.execute(
            "SELECT username, is_admin, COALESCE(token_version, 0) AS token_version"
            " FROM users WHERE id = ?", (user_id,)).fetchone()
    # Uniewaznienie dotyczy WSZYSTKICH sesji, wiec osoba zmieniajaca haslo tez
    # stracilaby dostep. Oddajemy jej swiezy token — pozostale urzadzenia
    # (i ewentualny napastnik) musza zalogowac sie ponownie.
    d = dict(dane) if dane else {}
    return {
        "ok": True,
        "message": "Hasło zmienione. Pozostałe sesje zostały wylogowane.",
        "access_token": _make_token(d.get("username", ""), user_id,
                                    bool(d.get("is_admin", False)),
                                    int(d.get("token_version") or 0)),
    }


# B10 — WYŁĄCZNIK dla wyciekłego tokenu.
#
# `token_version` (B1) unieważnia tokeny przy ZMIANIE HASŁA. Ale gdy hasło jest
# w porządku, a wyciekła sama kopia tokenu — z cudzego urządzenia, ze wspólnego
# komputera, z logu — nie było jak jej odciąć bez zmiany hasła.
#
# CZEGO TO *NIE* ROBI, powiedziane wprost zamiast ukryte:
#   * NIE WYKRYWA kradzieży. Token jest bezstanowy i wygląda identycznie
#     u właściciela i u napastnika.
#   * NIE WIĄŻE tokenu z urządzeniem ani adresem. Sprawdzone i ODRZUCONE: komórka
#     zmienia adres przy każdym przejściu między LTE a wifi, więc powiązanie z IP
#     wylogowywałoby prawdziwych użytkowników po kilka razy dziennie. Zabezpieczenie,
#     które psuje się samo, uczy ludzi ignorować swoje komunikaty — a napastnik
#     w tej samej sieci i tak je omija.
#
# Wykrycie zostaje po stronie CZŁOWIEKA (`last_login_at` w `/auth/me`), tak jak
# w bankach: widzisz logowanie o 3 w nocy i wiesz, że masz kliknąć ten przycisk.
@router.post("/auth/logout-all", status_code=status.HTTP_200_OK)
def logout_all(user_id: int = Depends(require_auth)):
    """Unieważnia WSZYSTKIE wydane tokeny i oddaje wołającemu świeży."""
    from footstats.utils.db import connect

    with connect() as conn:
        _uniewaznij_sesje(conn, user_id)
        dane = conn.execute(
            "SELECT username, is_admin, COALESCE(token_version, 0) AS token_version"
            " FROM users WHERE id = ?", (user_id,)).fetchone()

    # Bez oddania świeżego tokenu przycisk odcinałby także osobę, która go klika —
    # a wtedy każde użycie kończy się ponownym logowaniem i ludzie przestają go używać.
    d = dict(dane) if dane else {}
    return {
        "ok": True,
        "message": "Wszystkie pozostałe sesje zostały wylogowane.",
        "access_token": _make_token(d.get("username", ""), user_id,
                                    bool(d.get("is_admin", False)),
                                    int(d.get("token_version") or 0)),
    }


# ── Reset hasła (forgot / reset) — token JWT purpose=reset, 1h ──────────────
_RESET_EXPIRE_MINUTES = 60
_GENERIC_RESET_MSG = "Jeśli konto istnieje, wysłaliśmy link resetu na podany e-mail."


def _make_reset_token(user_id: int, token_version: int) -> str:
    """Krótki JWT (1h) do resetu hasła — claim purpose=reset odróżnia go od login-tokenu.

    `tv` (wersja sesji z chwili wystawienia) robi z tego token JEDNORAZOWY:
    udany reset podbija `token_version`, więc drugie użycie tego samego linku
    trafia na niezgodność wersji. Do 24.09.2026 claimu nie było i ten sam link
    ustawiał hasło dowolną liczbę razy przez godzinę — a linki wyciekają inaczej
    niż hasła (skrzynka, historia przeglądarki, kopia maila na innym urządzeniu).
    """
    exp = datetime.now(timezone.utc) + timedelta(minutes=_RESET_EXPIRE_MINUTES)
    return jwt.encode(
        {"uid": user_id, "purpose": "reset", "tv": int(token_version), "exp": exp},
        _secret(), algorithm=_ALGORITHM,
    )


class ForgotPasswordRequest(BaseModel):
    email: str

    @field_validator("email")
    @classmethod
    def email_valid(cls, v: str) -> str:
        v = v.strip().lower()
        if not _EMAIL_RE.match(v):
            raise ValueError("Nieprawidłowy e-mail")
        return v


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def password_strong(cls, v: str) -> str:
        if len(v) < 8:
            raise ValueError("Hasło musi mieć min. 8 znaków")
        return v


@router.post("/auth/forgot-password", status_code=status.HTTP_200_OK)
@limiter.limit("5/minute")
def forgot_password(request: Request, req: ForgotPasswordRequest):
    """Wysyła link resetu jeśli e-mail istnieje. ZAWSZE 200 + generyczny komunikat
    (brak enumeracji kont). Błąd DB/mailera nie może wyciec — graceful."""
    generic = {"message": _GENERIC_RESET_MSG}
    try:
        user = get_user_by_email(req.email)
    except Exception as e:  # noqa: BLE001 — DB/psycopg2/offline: ZAWSZE 200, nie wyciekaj enumeracji
        log.warning("forgot-password: lookup e-maila nieudany (graceful): %s", e)
        return generic
    if not user:
        return generic
    token = _make_reset_token(user["id"], int(user.get("token_version") or 0))
    base = os.getenv("FRONTEND_URL", "").rstrip("/")
    link = f"{base}/reset-password?token={token}"
    try:
        from footstats.utils.mailer import send_password_reset_email
        send_password_reset_email(req.email, link)
    except Exception as e:  # noqa: BLE001 — mailer/HTTP: nie blokuj i nie wyciekaj
        log.warning("forgot-password: wysyłka maila nieudana (graceful): %s", e)
    return generic


@router.post("/auth/reset-password", status_code=status.HTTP_200_OK)
@limiter.limit("5/minute")
def reset_password(request: Request, req: ResetPasswordRequest):
    """Ustawia nowe hasło na podstawie tokenu resetu (purpose=reset, ≤1h)."""
    try:
        payload = jwt.decode(req.token, _secret(), algorithms=[_ALGORITHM])
    except PyJWTError:
        raise HTTPException(status_code=400, detail="Nieprawidłowy lub wygasły token")
    if payload.get("purpose") != "reset" or not payload.get("uid"):
        raise HTTPException(status_code=400, detail="Nieprawidłowy token resetu")

    # JEDNORAZOWOŚĆ. Token niesie wersję sesji z chwili wystawienia; udany reset
    # ją podbija, więc drugie użycie tego samego linku tu odpada. FAIL CLOSED:
    # brak claimu (token sprzed 24.09.2026) i nieczytelna wersja też odpadają —
    # „nie wiem, więc przepuszczam" znosiłoby ochronę dokładnie przy awarii bazy,
    # a koszt odmowy to jedno ponowne kliknięcie „nie pamiętam hasła".
    wersja_tokenu = payload.get("tv")
    stan = stan_sesji(int(payload["uid"])) if wersja_tokenu is not None else None
    if wersja_tokenu is None or stan is None or stan["wersja"] != int(wersja_tokenu):
        log.warning("reset hasla odrzucony dla uid=%s — wersja tokenu %s, w bazie %s",
                    payload.get("uid"), wersja_tokenu,
                    None if stan is None else stan["wersja"])
        raise HTTPException(status_code=400, detail="Nieprawidłowy lub wygasły token")

    new_hash = bcrypt.hashpw(req.new_password.encode(), bcrypt.gensalt()).decode()
    from footstats.utils.db import connect
    with connect() as conn:
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ? AND is_active = TRUE",
            (new_hash, payload["uid"]),
        )
        # Reset hasla to najczestsza reakcja na przejecie konta — musi wyrzucic
        # napastnika ze wszystkich urzadzen, nie tylko zmienic haslo.
        _uniewaznij_sesje(conn, int(payload["uid"]))
    return {"ok": True, "message": "Hasło zmienione. Możesz się zalogować."}


class DeleteAccountRequest(BaseModel):
    password: str


@router.delete("/auth/me", status_code=status.HTTP_200_OK)
def delete_account(req: DeleteAccountRequest, user_id: int = Depends(require_auth)):
    """Samodzielne usuniecie konta (RODO — prawo do bycia zapomnianym).

    Anonimizuje dane osobowe (username, email, haslo) i deaktywuje konto.
    Historyczne kupony/predykcje zostaja zachowane (rozliczenia, statystyki)
    z odwolaniem do zanonimizowanego usera.
    """
    from footstats.utils.db import connect

    with connect() as conn:
        row = conn.execute(
            "SELECT password_hash, is_admin FROM users WHERE id = ? AND is_active = TRUE", (user_id,)
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Użytkownik nie znaleziony")
    if row["is_admin"]:
        raise HTTPException(status_code=400, detail="Konto administratora nie można usunąć tą metodą")
    if not _verify_password(req.password, row["password_hash"]):
        raise HTTPException(status_code=403, detail="Nieprawidłowe hasło")

    anon_hash = bcrypt.hashpw(os.urandom(32), bcrypt.gensalt()).decode()
    with connect() as conn:
        conn.execute(
            "UPDATE users SET username = ?, email = NULL, birth_ym = NULL, password_hash = ?,"
            " is_active = FALSE WHERE id = ?",
            (f"deleted_user_{user_id}", anon_hash, user_id),
        )
    return {"ok": True, "message": "Konto usunięte"}


class MeResponse(BaseModel):
    id: int
    username: str
    email: Optional[str] = None
    is_admin: bool
    telegram_chat_id: Optional[str] = None
    # Zgoda na obecnosc w rankingu typerow. Bez niej GUI nie wie, w ktorym
    # stanie jest przelacznik, i musialoby zgadywac przy kazdym otwarciu.
    leaderboard_opt_in: bool = False
    # None = konto sprzed 10.09.2026 bez podanego wieku → GUI prosi o uzupełnienie.
    birth_ym: Optional[str] = None


@router.get("/auth/me", response_model=MeResponse)
def get_me(user_id: int = Depends(require_auth)) -> MeResponse:
    from footstats.utils.db import connect
    with connect() as conn:
        row = conn.execute(
            "SELECT id, username, email, is_admin, telegram_chat_id,"
            " leaderboard_opt_in, birth_ym"
            " FROM users WHERE id = ? AND is_active = TRUE",
            (user_id,),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Użytkownik nie znaleziony")
    return MeResponse(**dict(row))


class BirthRequest(BaseModel):
    birth_ym: str

    @field_validator("birth_ym")
    @classmethod
    def birth_ym_valid(cls, v: str) -> str:
        return sprawdz_miesiac_urodzenia(v)


@router.post("/auth/birth", status_code=status.HTTP_200_OK)
def set_birth(req: BirthRequest, user_id: int = Depends(require_auth)) -> dict:
    """Uzupełnienie miesiąca/roku urodzenia przez konta sprzed 10.09.2026.

    Wpis niepełnoletni odpada już na walidatorze (422) i NIE trafia do bazy.
    Raz zapisanej daty nie da się nadpisać — inaczej wystarczyłoby próbować
    kolejnych lat, aż ranking czy inne funkcje przestaną blokować.
    """
    from footstats.utils.db import connect

    with connect() as conn:
        cur = conn.execute(
            "UPDATE users SET birth_ym = ? WHERE id = ? AND birth_ym IS NULL",
            (req.birth_ym, user_id),
        )
    if cur.rowcount == 0:
        raise HTTPException(status_code=409, detail="Data urodzenia jest już zapisana")
    return {"ok": True, "birth_ym": req.birth_ym}


_TELEGRAM_ID_RE = re.compile(r"^-?\d{1,20}$")


class TelegramRequest(BaseModel):
    chat_id: str = ""

    @field_validator("chat_id")
    @classmethod
    def chat_id_valid(cls, v: str) -> str:
        v = (v or "").strip()
        # Pusty = odłączenie powiadomień. Inaczej musi być numerycznym Telegram ID.
        if v and not _TELEGRAM_ID_RE.match(v):
            raise ValueError("chat_id musi być numerycznym Telegram ID (od @userinfobot)")
        return v


@router.post("/auth/telegram", status_code=status.HTTP_200_OK)
def set_telegram_chat_id(req: TelegramRequest, user_id: int = Depends(require_auth)):
    """
    FAZA 15.6: ustaw/wyczyść telegram_chat_id użytkownika (powiadomienia per-user).
    UWAGA — DEPRECATED jako ścieżka weryfikacji: brak dowodu własności czatu,
    user deklaruje dowolny chat_id (może podszyć się pod cudzy czat). Zostaje
    dla kompatybilności z GUI Settings (np. ręczne odłączenie / fallback),
    ale preferowaną, bezpieczną ścieżką jest nonce `/start <nonce>` przez webhook
    bota — patrz `telegram_link_start()` (FAZA 15.7).
    """
    from footstats.utils.db import connect
    chat_id = req.chat_id.strip() or None
    with connect() as conn:
        conn.execute(
            "UPDATE users SET telegram_chat_id = ? WHERE id = ?",
            (chat_id, user_id),
        )
    return {"ok": True, "telegram_chat_id": chat_id}


_NONCE_TTL_SECONDS = 900


@router.post("/telegram/link/start", status_code=status.HTTP_200_OK)
def telegram_link_start(user_id: int = Depends(require_auth)) -> dict:
    """
    FAZA 15.7 (D7): generuje jednorazowy nonce do weryfikacji własności czatu
    Telegram. User wysyła `/start <nonce>` do bota — webhook (telegram_bot.py)
    wiąże faktyczny chat_id nadawcy z kontem, eliminując możliwość podszycia
    się pod cudzy czat (bug w `set_telegram_chat_id`, gdzie user deklarował
    chat_id bez dowodu kontroli nad nim).
    """
    from footstats.utils.db import connect

    nonce = secrets.token_urlsafe(8)
    # UTC — porównuje to bot Telegram, który może chodzić w innej strefie niż API.
    expires_at = (datetime.now(timezone.utc) + timedelta(seconds=_NONCE_TTL_SECONDS)).strftime("%Y-%m-%d %H:%M:%S")
    with connect() as conn:
        conn.execute(
            "UPDATE users SET telegram_link_nonce = ?, telegram_link_nonce_exp = ? WHERE id = ?",
            (nonce, expires_at, user_id),
        )
    bot_name = os.environ.get("TELEGRAM_BOT_USERNAME", "FootStatsBot")
    return {
        "nonce": nonce,
        "instructions": f"Wyślij /start {nonce} do @{bot_name}",
        "expires_in": _NONCE_TTL_SECONDS,
    }


class ChangeUsernameRequest(BaseModel):
    current_password: str
    new_username: str

    @field_validator("new_username")
    @classmethod
    def new_username_valid(cls, v: str) -> str:
        return sprawdz_login(v)


@router.post("/auth/change-username", response_model=TokenResponse)
def change_username(req: ChangeUsernameRequest, user_id: int = Depends(require_auth)) -> TokenResponse:
    import psycopg2
    from footstats.utils.db import connect

    with connect() as conn:
        row = conn.execute(
            "SELECT password_hash, is_admin, COALESCE(token_version, 0) AS token_version"
            " FROM users WHERE id = ? AND is_active = TRUE", (user_id,)
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Użytkownik nie znaleziony")
    if not _verify_password(req.current_password, row["password_hash"]):
        raise HTTPException(status_code=403, detail="Nieprawidłowe aktualne hasło")
    try:
        with connect() as conn:
            conn.execute("UPDATE users SET username = ? WHERE id = ?", (req.new_username, user_id))
    except psycopg2.errors.UniqueViolation:
        raise HTTPException(status_code=409, detail=f"Login '{req.new_username}' jest już zajęty")
    # Token MUSI nieść bieżącą wersję sesji: po zmianie hasła token_version > 0,
    # a token z tv=0 odpadłby na `_sprawdz_wersje` przy następnym żądaniu.
    return TokenResponse(access_token=_make_token(
        req.new_username, user_id, bool(row["is_admin"]),
        int(dict(row).get("token_version") or 0)))
