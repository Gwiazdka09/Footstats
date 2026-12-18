"""
telegram_notify.py – wysyłanie kuponów FootStats na Telegram.

Konfiguracja w .env:
    TELEGRAM_BOT_TOKEN=123456:ABC-DEF...
    TELEGRAM_CHAT_ID=-1001234567890   (lub Twoje user ID)

Jak uzyskać:
    1. Stwórz bota przez @BotFather → /newbot → skopiuj token
    2. Wyślij /start do swojego bota
    3. Wejdź na: https://api.telegram.org/bot<TOKEN>/getUpdates
       i skopiuj "chat":{"id": ...}

Użycie:
    from footstats.utils.telegram_notify import send_kupon, telegram_dostepny
    if telegram_dostepny():
        send_kupon(dane_kuponu, stawka_a=10, stawka_b=5)
"""

import hashlib
import json
import html
import logging
import os
import psycopg2
import requests
from datetime import datetime, timedelta
from pathlib import Path
from dotenv import load_dotenv

from footstats.utils.db import connect as _connect

load_dotenv()

log = logging.getLogger(__name__)

# Awarie bazy: psycopg2, RuntimeError z puli połączeń, OSError (sieć).
_AWARIE_BAZY = (psycopg2.Error, RuntimeError, OSError)


def _esc(v) -> str:
    """Escape <, >, & dla parse_mode=HTML Telegrama. Nazwy drużyn z '<'/'&' powodowały
    HTTP 400 'can't parse entities' → cicha 'blad wysylki' (06-22)."""
    return html.escape(str(v), quote=False)

TELEGRAM_API = "https://api.telegram.org/bot{token}/{method}"
_DEDUP_FILE = Path(__file__).resolve().parents[3] / "data" / "telegram_dedup.json"

_DEDUP_WINDOW_DAYS = 3  # ile dni wstecz sprawdzamy dedup


def _kupon_hash(dane: dict) -> str:
    """Skrót treści kuponu — na podstawie mecz+typ wszystkich nóg."""
    parts: list[str] = []
    for key in ("kupon_a", "kupon_b", "kupon_c", "kupon_d"):
        for z in (dane.get(key) or {}).get("zdarzenia", []):
            parts.append(f"{z.get('mecz','?')}|{z.get('typ','?')}")
    payload = "|".join(sorted(parts))
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def _wczytaj_dedup() -> dict:
    """Historia wysyłek. Brak pliku to stan normalny (pierwszy przebieg) — cisza.

    Uszkodzony plik to co innego: rozjeżdża się wtedy CAŁA deduplikacja i ten sam
    kupon może pójść drugi raz. Poprzednio oba przypadki wpadały do jednego
    `except (FileNotFoundError, json.JSONDecodeError)` bez logu, więc uszkodzenie
    było nieodróżnialne od pierwszego uruchomienia.
    """
    try:
        return json.loads(_DEDUP_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, OSError, UnicodeDecodeError) as e:
        log.warning("Telegram: plik dedup uszkodzony (%s) — zaczynam od zera,"
                    " możliwa powtórna wysyłka: %s", _DEDUP_FILE, e)
        return {}


def _already_sent_recently(h: str) -> bool:
    """Zwraca True jeśli hash wysłany w ostatnich _DEDUP_WINDOW_DAYS dniach."""
    data = _wczytaj_dedup()
    today = datetime.now().date()
    for offset in range(_DEDUP_WINDOW_DAYS):
        dzien = (today - timedelta(days=offset)).strftime("%Y-%m-%d")
        if h in data.get(dzien, []):
            return True
    return False


def _mark_sent(h: str) -> None:
    """Zapis znacznika do pliku. Błąd dysku nie może wywrócić wysyłki — tylko warning."""
    dzis = datetime.now().strftime("%Y-%m-%d")
    data = _wczytaj_dedup()
    data.setdefault(dzis, [])
    if h not in data[dzis]:
        data[dzis].append(h)
    _zapisz_dedup(data)


def _zapisz_dedup(data: dict) -> None:
    """Zapisuje ostatnie 7 dni historii; OSError → warning (bez cichego połykania)."""
    cutoff = sorted(data)[-7:]
    try:
        _DEDUP_FILE.parent.mkdir(parents=True, exist_ok=True)
        _DEDUP_FILE.write_text(
            json.dumps({k: data[k] for k in cutoff}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError as e:
        log.warning("Telegram: nie można zapisać pliku dedup %s — możliwa"
                    " powtórna wysyłka: %s", _DEDUP_FILE, e)


def _zwolnij_plik(h: str) -> None:
    """Usuwa znacznik z pliku (wysyłka się nie udała — kolejny przebieg ponowi)."""
    data = _wczytaj_dedup()
    zmieniono = False
    for dzien, hashe in data.items():
        if h in hashe:
            data[dzien] = [x for x in hashe if x != h]
            zmieniono = True
    if zmieniono:
        _zapisz_dedup(data)


# --- Dedup w Postgresie (Cloud Run ma ulotny dysk) -------------------------
_SQL_CREATE_SENT = "CREATE TABLE IF NOT EXISTS telegram_sent (hash TEXT NOT NULL, sent_date DATE NOT NULL, PRIMARY KEY (hash, sent_date))"  # noqa: E501
_SQL_CLAIM_SENT = "INSERT INTO telegram_sent (hash, sent_date) SELECT ?, ? WHERE NOT EXISTS (SELECT 1 FROM telegram_sent WHERE hash = ? AND sent_date >= ?) ON CONFLICT DO NOTHING RETURNING hash"  # noqa: E501
_SQL_RELEASE_SENT = "DELETE FROM telegram_sent WHERE hash = ? AND sent_date = ?"


def _db_dedup_wlaczony() -> bool:
    return bool(os.getenv("DATABASE_URL", "").strip())


def _zajmij_db(h: str) -> bool:
    """Atomowe zajęcie hasha w bazie. True = wolno wysyłać, False = już wysłane."""
    dzis = datetime.now().date()
    okno = dzis - timedelta(days=_DEDUP_WINDOW_DAYS - 1)
    with _connect() as conn:
        conn.execute(_SQL_CREATE_SENT)
        row = conn.execute(_SQL_CLAIM_SENT, (h, dzis, h, okno)).fetchone()
    return row is not None


def _zwolnij_db(h: str) -> None:
    with _connect() as conn:
        conn.execute(_SQL_RELEASE_SENT, (h, datetime.now().date()))


def _zajmij_wysylke(h: str) -> bool:
    """Zajmuje prawo do wysyłki PRZED wysłaniem. Baza, a przy jej braku/błędzie plik."""
    if _db_dedup_wlaczony():
        try:
            return _zajmij_db(h)
        except _AWARIE_BAZY as e:
            log.warning("Telegram: dedup w bazie nie działa (%s) — fallback plikowy",
                        type(e).__name__)
    if _already_sent_recently(h):
        return False
    _mark_sent(h)
    return True


def _zwolnij_wysylke(h: str) -> None:
    """Cofa zajęcie po nieudanej wysyłce, by kolejny przebieg mógł ponowić."""
    if _db_dedup_wlaczony():
        try:
            _zwolnij_db(h)
        except _AWARIE_BAZY as e:
            log.warning("Telegram: nie udało się zwolnić znacznika w bazie (%s)",
                        type(e).__name__)
    _zwolnij_plik(h)


def opisz_blad_bez_tokena(e: Exception, token: str | None = None) -> str:
    """Opis wyjątku do logu z zamaskowanym tokenem bota.

    Wyjątki `requests` zawierają pełny URL `/bot<TOKEN>/sendMessage` — logowanie
    `%s` wycieka token do logów (Cloud Logging).
    """
    if token is None:
        token = _get_credentials()[0]
    opis = str(e)
    if token:
        opis = opis.replace(token, "***")
    return f"{type(e).__name__}: {opis}"


def _get_credentials() -> tuple[str, str]:
    token   = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    return token, chat_id


def telegram_dostepny() -> bool:
    """Zwraca True jeśli TELEGRAM_BOT_TOKEN i TELEGRAM_CHAT_ID są w .env."""
    token, chat_id = _get_credentials()
    return bool(token and chat_id)


def _send(text: str, parse_mode: str = "HTML", chat_id: str | None = None) -> bool:
    """
    Wysyła wiadomość na Telegram. Zwraca True jeśli sukces.
    chat_id: opcjonalny — gdy podany, wysyła do tego czatu (per-user, 15.6);
    inaczej globalny TELEGRAM_CHAT_ID z env (bot autonomiczny → admin).
    """
    # Test bez mocka nie może wysłać na prawdziwy czat (audyt 7.11).
    if os.getenv("PYTEST_CURRENT_TEST"):
        log.debug("Telegram: pomijam wysylke w trakcie testow")
        return False
    token, env_chat = _get_credentials()
    target = (chat_id or env_chat or "").strip()
    if not token or not target:
        log.warning("Telegram _send: brak %s — pomijam wysyłkę",
                    "TELEGRAM_BOT_TOKEN" if not token else "chat_id")
        return False
    try:
        r = requests.post(
            TELEGRAM_API.format(token=token, method="sendMessage"),
            json={
                "chat_id":    target,
                "text":       text,
                "parse_mode": parse_mode,
                "disable_web_page_preview": True,
            },
            timeout=15,
        )
        if r.ok:
            return True

        # Najczęstsza przyczyna 400: niezaescapowane <,>,& w treści (HTML parse).
        log.warning("Telegram _send: HTTP %s — %s", r.status_code, (r.text or "")[:250])

        # Jedno ponowienie BEZ formatowania. Escapujemy każde pole, ale wystarczy
        # jedno przeoczone (23.08: `ostrzezenia`), żeby cała wiadomość przepadła.
        # Brzydsza wiadomość jest lepsza niż cisza. Tylko dla odmowy PARSERA —
        # blokada bota czy zły chat_id nie naprawią się ponowieniem.
        if parse_mode and r.status_code == 400 and "parse entities" in (r.text or ""):
            log.warning("Telegram _send: ponawiam bez formatowania")
            r2 = requests.post(
                TELEGRAM_API.format(token=token, method="sendMessage"),
                json={"chat_id": target, "text": text,
                      "disable_web_page_preview": True},
                timeout=15,
            )
            if not r2.ok:
                log.error("Telegram _send: ponowienie tez odrzucone (HTTP %s) —"
                          " wiadomosc NIE dotarla: %s",
                          r2.status_code, (r2.text or "")[:250])
            return r2.ok
        return False
    except requests.RequestException as e:
        log.warning("Telegram _send: błąd sieci: %s", opisz_blad_bez_tokena(e, token))
        return False


def send_message_to_user(user_id: int, text: str) -> bool:
    """
    FAZA 15.6: wyślij wiadomość do konkretnego użytkownika (jego telegram_chat_id).
    Zwraca False gdy user nie ma ustawionego chat_id. Nie rusza globalnego flow.
    """
    try:
        from footstats.utils.db import connect
        with connect() as conn:
            row = conn.execute(
                "SELECT telegram_chat_id FROM users WHERE id = ?", (user_id,)
            ).fetchone()
        chat_id = row["telegram_chat_id"] if row else None
    # Wężej niż `except Exception` i Z LOGIEM. Poprzednia wersja zwracała `False`
    # bez słowa, więc nieudane powiadomienie wyglądało tak samo jak użytkownik bez
    # podpiętego Telegrama — a błąd w NASZYM kodzie (literówka, zły typ) znikał
    # razem z nim. Powiadomienie nadal nie może wywalić potoku, ale ma zostawić ślad.
    except (*_AWARIE_BAZY, KeyError, TypeError, ValueError) as e:
        log.warning("Telegram: nie udało się pobrać chat_id użytkownika %s: %s",
                    user_id, e)
        return False
    if not chat_id:
        return False
    return _send(text, chat_id=str(chat_id))


def _format_zdarzenia(zdarzenia: list[dict]) -> str:
    linie = []
    for z in zdarzenia:
        verified = "✓" if z.get("_verified") else "?"
        linie.append(
            f"  {z.get('nr', '')}. {_esc(z.get('mecz', '?'))} "
            f"<b>{_esc(z.get('typ', '?'))}</b> @{z.get('kurs', 0):.2f} {verified}"
        )
    return "\n".join(linie)


def send_kupon(dane: dict, stawka_a: float = 10.0, stawka_b: float = 5.0) -> bool:
    """
    Formatuje i wysyła kupon na Telegram.
    dane – słownik z kluczami: kupon_a, kupon_b, top3, ostrzezenia
    """
    h = _kupon_hash(dane)
    if not _zajmij_wysylke(h):
        return False  # identyczny kupon już wysłany w ostatnich 3 dniach

    dzis   = datetime.now().strftime("%d.%m.%Y %H:%M")
    linie  = [f"<b>FootStats {dzis}</b>"]

    for label, kupon_key, stawka in [
        ("KUPON A", "kupon_a", stawka_a),
        ("KUPON B", "kupon_b", stawka_b),
        ("KUPON C", "kupon_c", stawka_a),
        ("KUPON D", "kupon_d", stawka_a),
    ]:
        kupon     = dane.get(kupon_key) or {}   # None w dniu bez typow
        zdarzenia = kupon.get("zdarzenia", [])
        if not zdarzenia:
            continue

        kurs_l  = kupon.get("kurs_laczny", 0) or 0
        wyg     = stawka * kurs_l * 0.88
        szansa  = kupon.get("szansa_wygranej_pct")
        n_nog   = len(zdarzenia)

        szansa_str = f" | szansa {szansa}%" if szansa else ""
        linie.append(
            f"\n<b>{label}</b> ({n_nog} {'noga' if n_nog==1 else 'nogi' if n_nog<=4 else 'nog'}"
            f", stawka {stawka:.0f} PLN{szansa_str})"
        )
        linie.append(_format_zdarzenia(zdarzenia))
        linie.append(
            f"  Kurs: <b>{kurs_l:.2f}</b> | Wygrana: <b>{wyg:.2f} PLN</b>"
        )

    top3 = dane.get("top3") or []
    if top3:
        linie.append("\n<b>TOP 3 typy:</b>")
        for row in top3[:3]:
            ev = row.get("ev_netto", 0) or 0
            linie.append(
                f"  • {_esc(row.get('mecz','?'))} <b>{_esc(row.get('typ','?'))}</b> "
                f"@{row.get('kurs',0):.2f} EV={ev:+.1f}%"
            )

    if dane.get("ostrzezenia"):
        # `_esc` OBOWIAZKOWO: tresc ostrzezen pochodzi od modelu jezykowego i z
        # listy wycietych halucynacji, wiec zawiera nawiasy i znaki nierownosci.
        # 23.08 tekst "kurs <1.20)." wywalil parser HTML Telegrama (HTTP 400)
        # i CALA dzienna wiadomosc przepadla.
        linie.append(f"\n⚠️ {_esc(dane['ostrzezenia'])}")

    msg = "\n".join(linie)
    ok = False
    try:
        ok = _send(msg)
    finally:
        if not ok:  # False albo wyjątek (propaguje dalej) — zwolnij zajęcie
            _zwolnij_wysylke(h)
    return ok


def send_wynik_update(match_id: int, mecz: str, ai_tip: str,
                      actual_result: str, tip_correct: int | None) -> bool:
    """Powiadomienie o wpisaniu wyniku do backtestu."""
    status = {1: "TRAFIONY ✅", 0: "PUDLO ❌", None: "? (nieznany)"}.get(
        tip_correct, "? (nieznany)"
    )
    msg = (
        f"<b>FootStats – wynik meczu</b>\n"
        f"{html.escape(str(mecz))}\n"
        f"Typ AI: <b>{html.escape(str(ai_tip))}</b>\n"
        f"Wynik: {html.escape(str(actual_result))} → {status}"
    )
    return _send(msg)


def send_draft_kupon(coupon_id: int, legs: list[dict], total_odds: float) -> bool:
    """
    Powiadomienie o zapisie kuponu DRAFT — alert że kandydaci są zaplanowani.
    Wysyłany po fazie draft, przed finalem.
    """
    dzis = datetime.now().strftime("%d.%m.%Y %H:%M")
    n = len(legs)
    linie = [
        f"<b>FootStats DRAFT #{coupon_id} \u2014 {dzis}</b>",
        f"Nogi: <b>{n}</b> | \u0141\u0105czny kurs: <b>{total_odds:.2f}</b>",
        "",
        "<b>Kandydaci:</b>",
    ]
    for leg in legs[:6]:
        home  = leg.get("home") or leg.get("gospodarz", "")
        away  = leg.get("away") or leg.get("goscie", "")
        tip   = leg.get("tip") or leg.get("typ", "?")
        odds  = leg.get("odds") or leg.get("kurs", 0.0)
        score = leg.get("decision_score", 0)
        # Fallback: parsuj pole "mecz" jeśli brak home/away
        if not home and not away:
            mecz = leg.get("mecz", "")
            if " vs " in mecz:
                home, away = mecz.split(" vs ", 1)
            elif " - " in mecz:
                home, away = mecz.split(" - ", 1)
            else:
                home, away = mecz, ""
        home = _esc(home.strip() or "?")
        away = _esc(away.strip() or "?")
        linie.append(f"  \u2022 {home} \u2013 {away} <b>{_esc(tip)}</b> @{float(odds):.2f} [score={score}]")
    linie.append("\n\u23f3 Status: DRAFT (fina\u0142 ~1h przed meczem)")
    return _send("\n".join(linie))


def send_message(text: str) -> bool:
    """Wysyła dowolną wiadomość tekstową na Telegram."""
    return _send(text)


def send_alert(title: str, body: str) -> bool:
    """Wysyła alert operacyjny (agent down, accuracy drop, itp.)."""
    # body moze zawierac celowy HTML od wolajacego (ten escapuje swoje dane sam);
    # tytul to zawsze czysty tekst (G-utils-9, Gemini 18.12).
    text = f"⚠️ <b>ALERT: {html.escape(title)}</b>\n{body}"
    return _send(text)


def send_stop_loss_alert(drawdown_pct: float, bankroll: float) -> bool:
    """Alert stop-loss: agent zapauzowany z powodu tygodniowego drawdownu."""
    text = (
        "🛑 <b>STOP-LOSS — AGENT ZAPAUZOWANY</b>\n"
        f"Tygodniowy drawdown: <b>{drawdown_pct:.1%}</b> (próg 20%)\n"
        f"Aktualny bankroll: <b>{bankroll:.0f} PLN</b>\n"
        "Saldo jest wirtualne. Odblokowanie następuje samo, gdy strata wyjdzie "
        "z okna 7 dni, albo przez STOP_LOSS_ZATRZYMUJE=0 na jobie."
    )
    return _send(text)


def check_and_alert_source_down(source_name: str, ok: bool, n_wyniki: int,
                                powod: str = "") -> bool:
    """
    Health-check pobierania danych (dlug techniczny #2 — single-source guard).

    Wysyla alert gdy zrodlo (np. Bzzoiro) jest niedostepne (ok=False) lub
    zwrocilo 0 wydarzen — pipeline moze dzialac w ciszy na pustych danych.
    Zawsze loguje WARNING przy problemie. Nie podnosi wyjatku gdy Telegram
    niedostepny (send_alert zwraca False bez kredencjalow).

    Zwraca True jesli alert zostal wyslany (problem wykryty), False gdy dane OK.
    """
    if ok and n_wyniki > 0:
        return False
    log.warning(
        "Scraper %s: %s wydarzen (ok=%s) — mozliwe ciche zrodlo danych",
        source_name, n_wyniki, ok,
    )
    # Przyczyna (np. "HTTP 410: The v1 football API has been retired") — bez niej
    # alert z 04.12 szedl 13 dni i nikt nie wiedzial, ze trzeba migrowac na v2.
    przyczyna = f"\nPrzyczyna: {html.escape(powod)}" if powod else ""
    send_alert(
        f"Scraper {source_name}: 0 wydarzeń / niedostępny",
        f"{html.escape(source_name)}: pobrano {n_wyniki} wydarzeń (ok={ok}) — pipeline może działać "
        f"na pustych danych.{przyczyna}",
    )
    return True


def check_and_alert_agent_down() -> bool:
    """True jeśli wysłano alert (agent >26h bez predykcji)."""
    from datetime import datetime, timedelta
    try:
        from footstats.utils.db import connect
        with connect() as _conn:
            row = _conn.execute(
                "SELECT MAX(created_at) AS last FROM predictions"
            ).fetchone()
            last = row["last"] if row else None
        if last is None or last < datetime.now() - timedelta(hours=26):
            age = "brak danych" if last is None else f"{int((datetime.now()-last).total_seconds()/3600)}h temu"
            send_alert("Agent DOWN", f"Ostatnia predykcja: {age}. Sprawdź logi!")
            return True
    except (*_AWARIE_BAZY, ValueError) as e:
        # `return False` znaczy „nie wysłano alertu", czyli w praktyce „jest dobrze".
        # Bez tego logu awaria SAMEGO CZUJNIKA wyglądała identycznie jak zdrowy stan
        # i nie zostawiała ani jednej linijki. Alertu tu nie wysyłamy świadomie:
        # skoro baza nie odpowiada, nie wiemy, czy agent faktycznie stoi.
        log.warning("Sprawdzenie 'agent down' nie doszło do skutku: %s", e)
    return False


def check_and_alert_accuracy(threshold_pct: float = 35.0, window: int = 20) -> bool:
    """True jeśli wysłano alert (rolling accuracy poniżej progu)."""
    try:
        from footstats.utils.db import connect
        with connect() as _conn:
            row = _conn.execute(
                "SELECT COUNT(*) AS cnt, SUM(CASE WHEN tip_correct=1 THEN 1 ELSE 0 END) AS won"
                " FROM (SELECT tip_correct FROM predictions WHERE tip_correct IS NOT NULL"
                " ORDER BY created_at DESC LIMIT ?) sub",
                (window,),
            ).fetchone()
        if row and row["cnt"] >= window:
            acc = (row["won"] or 0) / row["cnt"] * 100
            if acc < threshold_pct:
                send_alert(
                    "Accuracy DROP",
                    f"Rolling {window}: {acc:.1f}% &lt; {threshold_pct}% progu. Sprawdź kalibrację!",
                )
                return True
    except (*_AWARIE_BAZY, ValueError) as e:
        # Jak wyżej: cisza tutaj znaczyłaby „trafność w normie", choć nikt jej nie policzył.
        log.warning("Sprawdzenie trafności nie doszło do skutku: %s", e)
    return False
