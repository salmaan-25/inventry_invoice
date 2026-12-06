"""
Versioned cache helpers for list, lookup and dashboard responses.

Financial and stock data must never be served stale. Instead of deleting every
possible cache key when a model changes, each domain has a monotonically
increasing *version* key. Cached payload keys embed the current versions of the
namespaces they depend on, so bumping one version instantly orphans every old
entry for that domain.

Invalidation runs inside ``transaction.on_commit`` in production so concurrent
readers can never cache uncommitted data. Tests run inside an open transaction,
so development settings set ``CACHE_INVALIDATE_IMMEDIATE = True`` to exercise
the real invalidation path immediately.
"""

from __future__ import annotations

import hashlib
import logging
from typing import Callable, Iterable
from urllib.parse import urlencode

from django.conf import settings
from django.core.cache import cache
from django.db import transaction

logger = logging.getLogger(__name__)

NAMESPACES = frozenset(
    {
        "dashboard",
        "invoices",
        "customers",
        "products",
        "payments",
        "delivery",
        "expenses",
        "other_income",
        "company",
        "staff",
    }
)

_VERSION_KEY_PREFIX = "cache_version:"
_DATA_KEY_PREFIX = "cache_data:"
_MISS = object()


def _validate_namespaces(namespaces: Iterable[str]) -> tuple[str, ...]:
    """Return a deterministic, validated namespace tuple."""
    validated = tuple(sorted(set(namespaces)))
    unknown = set(validated) - NAMESPACES
    if unknown:
        raise ValueError(
            f"Unknown cache namespace(s): {', '.join(sorted(unknown))}"
        )
    return validated


def _namespace_version(namespace: str) -> int:
    """Read a namespace's current version (0 if it was never bumped)."""
    try:
        value = cache.get(f"{_VERSION_KEY_PREFIX}{namespace}")
    except Exception:  # pragma: no cover - defensive fail-open path
        logger.warning("Cache version read failed for %s", namespace)
        return 0
    if value is None:
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def get_version_token(namespaces: Iterable[str]) -> str:
    """Build a composite version token, e.g. ``v_invoices=12:v_payments=4``."""
    return ":".join(
        f"v_{namespace}={_namespace_version(namespace)}"
        for namespace in _validate_namespaces(namespaces)
    )


def _bump_now(namespaces: tuple[str, ...]) -> None:
    """Increment every version key, tolerating a temporarily unavailable cache."""
    for namespace in namespaces:
        key = f"{_VERSION_KEY_PREFIX}{namespace}"
        try:
            # Version keys must never expire: an expiring key could reset to 0
            # and collide with still-live cached payloads from the old version.
            if cache.add(key, 1, timeout=None):
                continue
            try:
                cache.incr(key)
            except ValueError:
                cache.set(key, 1, timeout=None)
        except Exception:  # pragma: no cover - defensive fail-open path
            logger.warning("Cache version bump failed for %s", namespace)


def bump_namespaces(*namespaces: str) -> None:
    """
    Invalidate every cached value that depends on the given namespaces.

    In production the bump is deferred until the surrounding transaction
    commits. In development/tests (``CACHE_INVALIDATE_IMMEDIATE``) it happens
    immediately so the cache is always coherent with the test transaction.
    """
    validated = _validate_namespaces(namespaces)

    if getattr(settings, "CACHE_INVALIDATE_IMMEDIATE", False):
        _bump_now(validated)
        return

    if transaction.get_autocommit():
        _bump_now(validated)
    else:
        transaction.on_commit(lambda: _bump_now(validated))


def _cache_key(namespaces: tuple[str, ...], key_suffix: str) -> str:
    token = ":".join(
        f"v_{namespace}={_namespace_version(namespace)}"
        for namespace in namespaces
    )
    digest = hashlib.sha256(str(key_suffix).encode("utf-8")).hexdigest()
    return f"{_DATA_KEY_PREFIX}{token}:{digest}"


def cached_get(
    namespaces: Iterable[str],
    key_suffix: str,
    ttl: int,
    builder: Callable[[], object],
):
    """
    Return a cached payload or build, store and return a fresh one.

    Only cache backend failures are swallowed (fail-open). Exceptions raised by
    ``builder`` (for example database errors) propagate normally.
    """
    validated = _validate_namespaces(namespaces)
    key = _cache_key(validated, key_suffix)

    try:
        cached = cache.get(key, _MISS)
    except Exception:  # pragma: no cover - defensive fail-open path
        logger.warning("Cache read failed for %s", validated)
        cached = _MISS

    # ``None`` is treated as a miss as well: fail-open backends may return
    # ``None`` instead of the requested default when Redis is unavailable.
    if cached is not _MISS and cached is not None:
        return cached

    value = builder()
    if value is not None:
        try:
            cache.set(key, value, timeout=ttl)
        except Exception:  # pragma: no cover - defensive fail-open path
            logger.warning("Cache write failed for %s", validated)
    return value


def list_cache_suffix(request) -> str:
    """
    Build a deterministic cache suffix for a list/detail response.

    The full sorted query string preserves filters and pagination, while the
    scheme/host keeps absolute ``next``/``previous`` links correct when the
    same API is reached through more than one hostname.
    """
    pairs = [
        (key, value)
        for key in sorted(request.query_params.keys())
        for value in request.query_params.getlist(key)
    ]
    query = urlencode(pairs)
    return f"{request.path}?{query}|{request.scheme}://{request.get_host()}"
