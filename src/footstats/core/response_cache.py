"""
response_cache.py – HTTP response caching with Cache-Control headers and TTL.

`private` w Cache-Control (audyt 24.09.2026): wiekszosc cache'owanych tras zwraca
dane KONKRETNEGO konta (kupony, statystyki, ustawienia). Bez `private` posrednik
— proxy, CDN — ma prawo potraktowac taka odpowiedz jak wspolna i podac ja
nastepnemu pytajacemu. Dzis przed API nic takiego nie stoi, ale postawienie CDN-a
jest zmiana infrastruktury, przy ktorej nikt nie zaglada do tego dekoratora.

Exports:
    cached_response(ttl_seconds, vary_by) → decorator for FastAPI routes
    cache_key_builder(request, vary_by) → cache key from request params
    clear_response_cache(prefix) → invalidate cache by pattern
"""

import asyncio
import hashlib
import threading
import time
from datetime import datetime
from functools import wraps
from typing import Any, Callable, Optional

from fastapi import Request, Response
from fastapi.encoders import jsonable_encoder
from starlette.responses import JSONResponse

_RESPONSE_CACHE: dict[str, dict[str, Any]] = {}
_CACHE_LOCK_TIME = 0
MAX_ENTRIES = 500
# Cache trzyma WYŁĄCZNIE serwer. Przeglądarka rozróżnia odpowiedzi po adresie, nie po
# koncie: z `max-age` drugi użytkownik na tym samym komputerze dostawał dane pierwszego,
# a `clear_response_cache()` po zapisie niczego dla niej nie zmieniał.
_NAGLOWEK_CACHE = "private, no-store"
_PUT_COUNT = 0
_CACHE_LOCK = threading.RLock()


def cache_key_builder(request_or_name: Request | str = None, vary_by: list[str] | None = None, vary_values: dict | None = None) -> str:
    """
    Build cache key from request path + vary_by parameters, or from function name + vary_by values.

    Args:
        request_or_name: FastAPI Request object OR function name string
        vary_by: List of parameter names to include in cache key
        vary_values: Dict of {param_name: value} for vary_by extraction (used with string name)

    Returns:
        Cache key string (hash of path/name + params)
    """
    vary_by = vary_by or []
    vary_values = vary_values or {}

    if isinstance(request_or_name, str):
        key_parts = [request_or_name]
        for param in vary_by:
            val = vary_values.get(param, "")
            if val is not None:
                key_parts.append(f"{param}={val}")
    else:
        request = request_or_name
        key_parts = [str(request.url.path)]
        qp = request.query_params
        if isinstance(qp, dict):
            qp_dict = qp
        else:
            qp_dict = dict(qp) if qp else {}

        if vary_by:
            for param in vary_by:
                val = qp_dict.get(param, "")
                if val:
                    key_parts.append(f"{param}={val}")
        else:
            for k, v in qp_dict.items():
                key_parts.append(f"{k}={v}")

    key_str = "|".join(str(k) for k in key_parts)
    # MD5 wyłącznie jako klucz cache (nie kryptografia) — usedforsecurity=False
    # uświadamia to bandit/CWE-327 i jest szybkie. Brak wartości bezpieczeństwa.
    _hash = hashlib.md5(key_str.encode(), usedforsecurity=False).hexdigest()
    return _hash


def cached_response(ttl_seconds: int = 300, vary_by: Optional[list[str]] = None):
    """
    Decorator for caching FastAPI endpoint responses.

    Args:
        ttl_seconds: Cache time-to-live (default 5 min)
        vary_by: List of query params that create separate cache entries

    Example:
        @app.get("/predict/{match_id}")
        @cached_response(ttl_seconds=600, vary_by=["user_id"])
        async def predict(match_id: str, user_id: str = "anonymous"):
            return {"prediction": "..."}
    """
    vary_by = vary_by or []

    def decorator(func: Callable) -> Callable:
        is_async = asyncio.iscoroutinefunction(func)

        if is_async:
            @wraps(func)
            async def async_wrapper(*args, **kwargs):
                request = None
                if args and hasattr(args[0], 'url') and hasattr(args[0], 'query_params'):
                    request = args[0]

                if request is not None:
                    vary_vals = {}
                    for param in vary_by:
                        if param in kwargs:
                            vary_vals[param] = kwargs[param]
                    cache_key = cache_key_builder(request, vary_by, vary_vals)
                else:
                    cache_key = cache_key_builder(func.__name__, vary_by, kwargs)

                with _CACHE_LOCK:
                    entry = _RESPONSE_CACHE.get(cache_key)
                    if entry is not None:
                        age = time.time() - entry["stored_at"]
                        if age < ttl_seconds:
                            response = JSONResponse(
                                content=entry["data"],
                                status_code=entry["status"],
                            )
                            response.headers["Cache-Control"] = _NAGLOWEK_CACHE
                            response.headers["X-Cache"] = "HIT"
                            return response

                result = await func(*args, **kwargs)

                if isinstance(result, Response):
                    body = result.body.decode() if isinstance(result.body, bytes) else result.body
                    try:
                        import json
                        data = json.loads(body) if isinstance(body, str) else body
                    except ValueError:
                        data = body
                    status = result.status_code
                else:
                    data = jsonable_encoder(result)
                    status = 200

                with _CACHE_LOCK:
                    global _PUT_COUNT
                    _RESPONSE_CACHE[cache_key] = {
                        "data": data,
                        "status": status,
                        "stored_at": time.time(),
                    }
                    _PUT_COUNT += 1
                    if _PUT_COUNT % 100 == 0:
                        _cleanup_expired(ttl_seconds)
                    if len(_RESPONSE_CACHE) > MAX_ENTRIES:
                        _evict_oldest()

                response = JSONResponse(content=data, status_code=status)
                response.headers["Cache-Control"] = _NAGLOWEK_CACHE
                response.headers["X-Cache"] = "MISS"
                return response

            return async_wrapper
        else:
            @wraps(func)
            def sync_wrapper(*args, **kwargs):
                request = None
                if args and hasattr(args[0], 'url') and hasattr(args[0], 'query_params'):
                    request = args[0]

                if request is not None:
                    vary_vals = {}
                    for param in vary_by:
                        if param in kwargs:
                            vary_vals[param] = kwargs[param]
                    cache_key = cache_key_builder(request, vary_by, vary_vals)
                else:
                    cache_key = cache_key_builder(func.__name__, vary_by, kwargs)

                with _CACHE_LOCK:
                    entry = _RESPONSE_CACHE.get(cache_key)
                    if entry is not None:
                        age = time.time() - entry["stored_at"]
                        if age < ttl_seconds:
                            response = JSONResponse(
                                content=entry["data"],
                                status_code=entry["status"],
                            )
                            response.headers["Cache-Control"] = _NAGLOWEK_CACHE
                            response.headers["X-Cache"] = "HIT"
                            return response

                result = func(*args, **kwargs)

                if isinstance(result, Response):
                    body = result.body.decode() if isinstance(result.body, bytes) else result.body
                    try:
                        import json
                        data = json.loads(body) if isinstance(body, str) else body
                    except ValueError:
                        data = body
                    status = result.status_code
                else:
                    data = jsonable_encoder(result)
                    status = 200

                with _CACHE_LOCK:
                    _RESPONSE_CACHE[cache_key] = {
                        "data": data,
                        "status": status,
                        "stored_at": time.time(),
                    }
                    global _PUT_COUNT
                    _PUT_COUNT += 1
                    if _PUT_COUNT % 100 == 0:
                        _cleanup_expired(ttl_seconds)
                    if len(_RESPONSE_CACHE) > MAX_ENTRIES:
                        _evict_oldest()

                response = JSONResponse(content=data, status_code=status)
                response.headers["Cache-Control"] = _NAGLOWEK_CACHE
                response.headers["X-Cache"] = "MISS"
                return response

            return sync_wrapper

    return decorator


def clear_response_cache(prefix: str = "") -> int:
    """
    Invalidate cache entries by prefix pattern.

    Args:
        prefix: Cache key prefix to match (empty = clear all)

    Returns:
        Number of entries cleared
    """
    with _CACHE_LOCK:
        if not prefix:
            count = len(_RESPONSE_CACHE)
            _RESPONSE_CACHE.clear()
            return count
        keys_to_remove = [k for k in _RESPONSE_CACHE if k.startswith(prefix)]
        for k in keys_to_remove:
            del _RESPONSE_CACHE[k]
    return len(keys_to_remove)


def response_cache_info() -> dict[str, Any]:
    """
    Get cache statistics.

    Returns:
        Dict with entry count, total size estimate, oldest/newest timestamps
    """
    with _CACHE_LOCK:
        if not _RESPONSE_CACHE:
            return {"entries": 0, "size_kb": 0, "oldest": None, "newest": None}

        timestamps = [v["stored_at"] for v in _RESPONSE_CACHE.values()]
        size_kb = sum(
            len(str(v["data"]).encode()) for v in _RESPONSE_CACHE.values()
        ) // 1024

        return {
            "entries": len(_RESPONSE_CACHE),
            "size_kb": size_kb,
            "oldest": datetime.fromtimestamp(min(timestamps)).isoformat() if timestamps else None,
            "newest": datetime.fromtimestamp(max(timestamps)).isoformat() if timestamps else None,
        }


def _evict_oldest() -> int:
    """Usuń najstarsze wpisy aż cache <= MAX_ENTRIES."""
    with _CACHE_LOCK:
        evicted = 0
        while len(_RESPONSE_CACHE) > MAX_ENTRIES:
            oldest_key = min(_RESPONSE_CACHE, key=lambda k: _RESPONSE_CACHE[k]["stored_at"])
            del _RESPONSE_CACHE[oldest_key]
            evicted += 1
    return evicted


def _cleanup_expired(ttl_seconds: int = 300) -> int:
    """Usuń wygaśnięte wpisy z cache i przytnij do MAX_ENTRIES."""
    with _CACHE_LOCK:
        now = time.time()
        stale = [k for k, v in _RESPONSE_CACHE.items() if (now - v["stored_at"]) > ttl_seconds]
        for k in stale:
            del _RESPONSE_CACHE[k]
        evicted = _evict_oldest()
    return len(stale) + evicted


def cleanup_stale_cache(ttl_seconds: int = 300) -> int:
    """Remove expired entries from cache (deprecated, use _cleanup_expired)."""
    return _cleanup_expired(ttl_seconds)
