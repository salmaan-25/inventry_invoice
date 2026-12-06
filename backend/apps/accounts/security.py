"""
Login lockout, IP blocking, and failed-attempt security tracking.

Applies specifically to `/api/auth/login/` (Django's `/admin/login/` is
intentionally left independent so the owner can always enter Admin to inspect
or block an attacker).
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.cache import cache
from rest_framework.exceptions import PermissionDenied, Throttled
from rest_framework.settings import api_settings

from apps.accounts.alerts import send_login_lockout_alert
from apps.accounts.models import BlockedIP

logger = logging.getLogger(__name__)

_IST = ZoneInfo("Asia/Kolkata")

_FAIL_IP_PREFIX = "auth_fail:ip:"
_FAIL_USER_PREFIX = "auth_fail:user:"
_LOCK_IP_PREFIX = "auth_lock:ip:"
_LOCK_USER_PREFIX = "auth_lock:user:"
_LOCK_GLOBAL_KEY = "auth_lock:global"
_ALERT_SENT_PREFIX = "auth_alert_sent:"
_BLOCKED_IP_PREFIX = "auth_blocked_ip:"


def _max_attempts() -> int:
    return int(getattr(settings, "LOGIN_MAX_FAILED_ATTEMPTS", 5))


def _freeze_seconds() -> int:
    return int(getattr(settings, "LOGIN_FREEZE_SECONDS", 300))


def _failure_window_seconds() -> int:
    return int(getattr(settings, "LOGIN_FAILURE_WINDOW_SECONDS", 600))


def _global_freeze_enabled() -> bool:
    return bool(getattr(settings, "LOGIN_GLOBAL_FREEZE_ON_LOCKOUT", True))


def get_client_ip(request) -> str:
    """
    Resolve the client IP address safely behind reverse proxies.

    When `REST_FRAMEWORK["NUM_PROXIES"]` is configured (e.g. 1 on Render),
    uses the `N`th-from-right entry of `X-Forwarded-For` so clients cannot
    spoof arbitrary leftmost `X-Forwarded-For` headers to bypass lockouts.
    """
    num_proxies = api_settings.NUM_PROXIES
    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    remote_addr = (request.META.get("REMOTE_ADDR") or "").strip()

    if num_proxies is not None:
        if num_proxies == 0 or not xff:
            return remote_addr
        addrs = [part.strip() for part in xff.split(",") if part.strip()]
        if not addrs:
            return remote_addr
        idx = max(0, len(addrs) - num_proxies)
        return addrs[idx]

    # Without NUM_PROXIES (local dev/tests), prefer REMOTE_ADDR unless absent.
    if remote_addr:
        return remote_addr
    if xff:
        return xff.split(",")[0].strip()
    return ""


def _normalized_username(username: str | None) -> str:
    if not isinstance(username, str):
        return ""
    return username.strip().lower()


def is_ip_blocked(ip_address: str) -> bool:
    """Check whether `ip_address` is permanently blocked in `BlockedIP`."""
    if not ip_address:
        return False

    cache_key = f"{_BLOCKED_IP_PREFIX}{ip_address}"
    try:
        cached = cache.get(cache_key)
        if cached is not None:
            return bool(cached)
    except Exception:
        pass

    blocked = BlockedIP.objects.filter(
        ip_address=ip_address, is_active=True
    ).exists()
    try:
        cache.set(cache_key, blocked, timeout=300)
    except Exception:
        pass
    return blocked


def invalidate_blocked_ip_cache(ip_address: str) -> None:
    if not ip_address:
        return
    try:
        cache.delete(f"{_BLOCKED_IP_PREFIX}{ip_address}")
    except Exception:
        pass


def check_login_allowed(request, username: str | None) -> None:
    """
    Verify the request is neither permanently IP-blocked nor temporarily frozen.
    Raises `PermissionDenied` (403) or `Throttled` (429).
    """
    ip_address = get_client_ip(request)
    if is_ip_blocked(ip_address):
        raise PermissionDenied("Access from this IP address has been blocked.")

    norm_user = _normalized_username(username)
    lock_keys = []
    if _global_freeze_enabled():
        lock_keys.append(_LOCK_GLOBAL_KEY)
    if ip_address:
        lock_keys.append(f"{_LOCK_IP_PREFIX}{ip_address}")
    if norm_user:
        lock_keys.append(f"{_LOCK_USER_PREFIX}{norm_user}")

    now = time.time()
    max_remaining = 0
    for key in lock_keys:
        try:
            unlock_ts = cache.get(key)
        except Exception:
            unlock_ts = None
        if unlock_ts:
            try:
                remaining = int(float(unlock_ts) - now)
            except (TypeError, ValueError):
                remaining = _freeze_seconds()
            if remaining > max_remaining:
                max_remaining = remaining

    if max_remaining > 0:
        raise Throttled(
            wait=max_remaining,
            detail=(
                "Too many failed login attempts. "
                "Login is temporarily frozen."
            ),
        )


def _increment_counter(key: str, window_seconds: int) -> int:
    try:
        if cache.add(key, 1, timeout=window_seconds):
            return 1
        try:
            return int(cache.incr(key))
        except ValueError:
            cache.set(key, 1, timeout=window_seconds)
            return 1
    except Exception:
        return 0


def record_failed_login(request, username: str | None) -> dict[str, int | bool]:
    """
    Increment failed-attempt counters and trigger the 5-minute freeze + email
    alert once `LOGIN_MAX_FAILED_ATTEMPTS` is reached.

    Returns a summary dict with `attempts_used`, `max_attempts`,
    `remaining_attempts`, `is_locked`, and `freeze_seconds`.
    """
    ip_address = get_client_ip(request)
    norm_user = _normalized_username(username)
    window = _failure_window_seconds()
    max_attempts = _max_attempts()

    ip_count = (
        _increment_counter(f"{_FAIL_IP_PREFIX}{ip_address}", window)
        if ip_address
        else 0
    )
    user_count = (
        _increment_counter(f"{_FAIL_USER_PREFIX}{norm_user}", window)
        if norm_user
        else 0
    )

    peak_count = max(ip_count, user_count)
    remaining = max(0, max_attempts - peak_count)

    if peak_count < max_attempts:
        return {
            "attempts_used": peak_count,
            "max_attempts": max_attempts,
            "remaining_attempts": remaining,
            "is_locked": False,
            "freeze_seconds": 0,
        }

    freeze_seconds = _freeze_seconds()
    now = time.time()
    unlock_ts = now + freeze_seconds

    lock_keys = []
    if _global_freeze_enabled():
        lock_keys.append(_LOCK_GLOBAL_KEY)
    if ip_address:
        lock_keys.append(f"{_LOCK_IP_PREFIX}{ip_address}")
    if norm_user:
        lock_keys.append(f"{_LOCK_USER_PREFIX}{norm_user}")

    for key in lock_keys:
        try:
            cache.set(key, unlock_ts, timeout=freeze_seconds)
        except Exception:
            pass

    # Deduplicate alert emails per freeze window (at most 1 email per 5 mins).
    alert_target = "global" if _global_freeze_enabled() else (norm_user or ip_address or "unknown")
    alert_key = f"{_ALERT_SENT_PREFIX}{alert_target}"
    should_send = True
    try:
        should_send = bool(cache.add(alert_key, 1, timeout=freeze_seconds))
    except Exception:
        should_send = True

    if should_send:
        now_ist = datetime.now(_IST)
        unlock_ist = now_ist + timedelta(seconds=freeze_seconds)
        user_agent = (request.META.get("HTTP_USER_AGENT") or "")[:300]
        send_login_lockout_alert(
            username=(username or "").strip() if isinstance(username, str) else "",
            ip_address=ip_address,
            user_agent=user_agent,
            attempt_count=peak_count,
            freeze_seconds=freeze_seconds,
            triggered_at_ist=now_ist.strftime("%d-%b-%Y %I:%M:%S %p IST"),
            unlock_at_ist=unlock_ist.strftime("%d-%b-%Y %I:%M:%S %p IST"),
            global_freeze=_global_freeze_enabled(),
        )

    return {
        "attempts_used": peak_count,
        "max_attempts": max_attempts,
        "remaining_attempts": 0,
        "is_locked": True,
        "freeze_seconds": freeze_seconds,
    }


def clear_login_failures(request, username: str | None) -> None:
    """Reset failure counters after a successful login."""
    ip_address = get_client_ip(request)
    norm_user = _normalized_username(username)
    keys = []
    if ip_address:
        keys.append(f"{_FAIL_IP_PREFIX}{ip_address}")
    if norm_user:
        keys.append(f"{_FAIL_USER_PREFIX}{norm_user}")
    if keys:
        try:
            cache.delete_many(keys)
        except Exception:
            pass
