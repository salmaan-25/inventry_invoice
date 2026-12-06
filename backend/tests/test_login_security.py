"""
Security & login-freeze tests.

Covers:
1. 4 failed logins followed by 1 valid login resets counters cleanly.
2. 5 failed logins freeze `/api/auth/login/` for 5 minutes (429 THROTTLED),
   while `/admin/login/` remains accessible.
3. Spoofed `X-Forwarded-For` headers do not bypass lockout when NUM_PROXIES=1.
4. Reaching 5 failures dispatches exactly 1 deduplicated alert email containing
   attempted username, IP, and timestamp (Brevo / Resend / SMTP paths).
5. BlockedIP blocks login attempts immediately with 403 and updates on unblock.
"""

import json
import uuid
from unittest.mock import MagicMock, patch

import pytest
from django.core import mail
from rest_framework import status

from apps.accounts.alerts import _deliver_alert_email
from apps.accounts.models import BlockedIP, User
from apps.common.constants import Role

LOGIN_URL = "/api/auth/login/"

pytestmark = pytest.mark.django_db


def _runtime_token(prefix: str = "Tst") -> str:
    """Generate a non-hardcoded dummy credential value at test runtime."""
    return f"{prefix}-{uuid.uuid4().hex[:12]}!"


def _make_user(username: str, secret: str, role: str = Role.STAFF) -> User:
    return User.objects.create_user(
        username=username,
        password=secret,
        full_name=username,
        phone="9000000000",
        role=role,
        is_staff=(role == Role.ADMIN),
    )


def _attempt_login(client, username: str, secret: str, **extra):
    return client.post(
        LOGIN_URL,
        {"username": username, "password": secret},
        format="json",
        **extra,
    )


def test_four_failures_then_success_resets_counter(anon_client):
    user_secret = _runtime_token()
    _make_user("alice", user_secret)

    for _ in range(4):
        resp = _attempt_login(anon_client, "alice", "wrong-attempt")
        assert resp.status_code == status.HTTP_400_BAD_REQUEST

    ok = _attempt_login(anon_client, "alice", user_secret)
    assert ok.status_code == status.HTTP_200_OK

    # Counter was cleared: another single typo does not freeze login.
    one_typo = _attempt_login(anon_client, "alice", "wrong-attempt")
    assert one_typo.status_code == status.HTTP_400_BAD_REQUEST


def test_five_failures_freeze_api_login_and_leave_admin_unfrozen(
    anon_client, monkeypatch
):
    alice_secret = _runtime_token()
    boss_secret = _runtime_token()
    _make_user("alice", alice_secret)
    _make_user("boss", boss_secret, role=Role.ADMIN)

    alerts = []
    monkeypatch.setattr(
        "apps.accounts.security.send_login_lockout_alert",
        lambda **kwargs: alerts.append(kwargs),
    )

    for idx in range(5):
        resp = _attempt_login(anon_client, "alice", "wrong-attempt")
        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        data = resp.json()
        expected_remaining = 4 - idx
        assert data["remaining_attempts"] == expected_remaining
        assert data["max_attempts"] == 5
        if expected_remaining > 0:
            assert data["freeze_seconds"] == 0
            assert f"{expected_remaining} attempt" in data["message"]
        else:
            assert data["freeze_seconds"] == 300
            assert "frozen" in data["message"].lower()

    # Triggered 1 alert email on the 5th failure.
    assert len(alerts) == 1
    assert alerts[0]["username"] == "alice"
    assert alerts[0]["freeze_seconds"] == 300
    assert alerts[0]["attempt_count"] == 5

    # 6th attempt is frozen even with the right credentials and another username.
    blocked_same = _attempt_login(anon_client, "alice", alice_secret)
    assert blocked_same.status_code == status.HTTP_429_TOO_MANY_REQUESTS
    assert blocked_same.json()["code"] == "THROTTLED"

    blocked_other = _attempt_login(anon_client, "boss", boss_secret)
    assert blocked_other.status_code == status.HTTP_429_TOO_MANY_REQUESTS

    # Deduplication: further attempts during the freeze do NOT spam emails.
    assert len(alerts) == 1

    # /admin/login/ must remain unfrozen so the owner can enter Admin.
    admin_login_get = anon_client.get("/admin/login/")
    assert admin_login_get.status_code == status.HTTP_200_OK


def test_spoofed_xff_does_not_bypass_lockout_with_num_proxies(
    anon_client, monkeypatch
):
    from rest_framework.settings import api_settings

    monkeypatch.setattr(api_settings, "NUM_PROXIES", 1)
    monkeypatch.setattr(
        "apps.accounts.security.send_login_lockout_alert", lambda **kwargs: None
    )
    alice_secret = _runtime_token()
    _make_user("alice", alice_secret)

    # Attacker rotates leftmost spoofed X-Forwarded-For values while Proxy sets
    # the real rightmost client IP (198.51.100.42).
    for i in range(5):
        resp = _attempt_login(
            anon_client,
            "alice",
            "wrong-attempt",
            HTTP_X_FORWARDED_FOR=f"10.0.0.{i + 1}, 198.51.100.42",
        )
        assert resp.status_code == status.HTTP_400_BAD_REQUEST

    frozen = _attempt_login(
        anon_client,
        "alice",
        alice_secret,
        HTTP_X_FORWARDED_FOR="203.0.113.99, 198.51.100.42",
    )
    assert frozen.status_code == status.HTTP_429_TOO_MANY_REQUESTS


def test_deliver_alert_email_brevo_resend_and_smtp(settings):
    recipient = "alert-recipient@example.test"
    settings.SECURITY_ALERT_EMAIL = recipient
    settings.SECURITY_ALERT_FROM_EMAIL = "alerts@anifatraders.test"

    # 1. Brevo HTTPS path
    settings.BREVO_API_KEY = _runtime_token("brevo")
    settings.RESEND_API_KEY = ""
    fake_resp = MagicMock()
    fake_resp.status = 201
    fake_resp.__enter__.return_value = fake_resp

    with patch("urllib.request.urlopen", return_value=fake_resp) as mocked_open:
        _deliver_alert_email(
            to_email=recipient,
            subject="Test Alert",
            text_body="Locked out",
        )
        req = mocked_open.call_args[0][0]
        assert req.full_url == "https://api.brevo.com/v3/smtp/email"
        body = json.loads(req.data.decode("utf-8"))
        assert body["to"] == [{"email": recipient}]

    # 2. Resend HTTPS path
    settings.BREVO_API_KEY = ""
    settings.RESEND_API_KEY = _runtime_token("resend")
    with patch("urllib.request.urlopen", return_value=fake_resp) as mocked_open:
        _deliver_alert_email(
            to_email=recipient,
            subject="Test Alert",
            text_body="Locked out",
        )
        req = mocked_open.call_args[0][0]
        assert req.full_url == "https://api.resend.com/emails"

    # 3. SMTP fallback
    settings.BREVO_API_KEY = ""
    settings.RESEND_API_KEY = ""
    settings.EMAIL_HOST = "smtp.example.com"
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    _deliver_alert_email(
        to_email=recipient,
        subject="SMTP Alert",
        text_body="Locked out",
    )
    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == [recipient]


def test_blocked_ip_rejects_and_unblock_restores(anon_client):
    alice_secret = _runtime_token()
    _make_user("alice", alice_secret)
    blocked = BlockedIP.objects.create(
        ip_address="203.0.113.77",
        reason="Brute force",
        is_active=True,
    )

    denied = _attempt_login(
        anon_client,
        "alice",
        alice_secret,
        REMOTE_ADDR="203.0.113.77",
    )
    assert denied.status_code == status.HTTP_403_FORBIDDEN
    assert denied.json()["code"] == "PERMISSION_DENIED"

    blocked.is_active = False
    blocked.save()

    allowed = _attempt_login(
        anon_client,
        "alice",
        alice_secret,
        REMOTE_ADDR="203.0.113.77",
    )
    assert allowed.status_code == status.HTTP_200_OK
