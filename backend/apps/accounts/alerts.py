"""
Non-blocking security alert email delivery for login lockouts.

Supports:
1. Brevo HTTPS API (BREVO_API_KEY) — free 300 emails/day, works on Render
   without blocked SMTP ports and without requiring a custom domain.
2. Resend HTTPS API (RESEND_API_KEY) — free tier over port 443.
3. Standard Django SMTP (EMAIL_HOST / EMAIL_HOST_USER / EMAIL_HOST_PASSWORD).
4. Logger fallback in local dev when no mail transport is configured.
"""

from __future__ import annotations

import json
import logging
import threading
import urllib.request

from django.conf import settings
from django.core.mail import send_mail

logger = logging.getLogger(__name__)


def _deliver_via_brevo(
    *,
    to_email: str,
    from_email: str,
    subject: str,
    text_body: str,
) -> None:
    payload = json.dumps(
        {
            "sender": {"name": "Anifa Traders Security", "email": from_email},
            "to": [{"email": to_email}],
            "subject": subject,
            "textContent": text_body,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://api.brevo.com/v3/smtp/email",
        data=payload,
        headers={
            "accept": "application/json",
            "content-type": "application/json",
            "api-key": settings.BREVO_API_KEY,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        if resp.status >= 300:
            raise RuntimeError(f"Brevo returned HTTP {resp.status}")


def _deliver_via_resend(
    *,
    to_email: str,
    from_email: str,
    subject: str,
    text_body: str,
) -> None:
    sender = from_email or "Anifa Traders Security <onboarding@resend.dev>"
    payload = json.dumps(
        {
            "from": sender,
            "to": [to_email],
            "subject": subject,
            "text": text_body,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://api.resend.com/emails",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {settings.RESEND_API_KEY}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        if resp.status >= 300:
            raise RuntimeError(f"Resend returned HTTP {resp.status}")


def _deliver_alert_email(
    *,
    to_email: str,
    subject: str,
    text_body: str,
) -> None:
    """Deliver a security alert email synchronously; called inside a worker thread."""
    if not to_email:
        logger.warning("SECURITY_ALERT_EMAIL is blank; alert skipped.")
        return

    from_email = (
        getattr(settings, "SECURITY_ALERT_FROM_EMAIL", "")
        or getattr(settings, "DEFAULT_FROM_EMAIL", "")
        or to_email
    )

    try:
        if getattr(settings, "BREVO_API_KEY", ""):
            _deliver_via_brevo(
                to_email=to_email,
                from_email=from_email,
                subject=subject,
                text_body=text_body,
            )
            logger.info("Sent security alert via Brevo to %s", to_email)
            return

        if getattr(settings, "RESEND_API_KEY", ""):
            _deliver_via_resend(
                to_email=to_email,
                from_email=getattr(settings, "SECURITY_ALERT_FROM_EMAIL", ""),
                subject=subject,
                text_body=text_body,
            )
            logger.info("Sent security alert via Resend to %s", to_email)
            return

        if getattr(settings, "EMAIL_HOST", ""):
            send_mail(
                subject=subject,
                message=text_body,
                from_email=from_email,
                recipient_list=[to_email],
                fail_silently=False,
            )
            logger.info("Sent security alert via SMTP to %s", to_email)
            return

        logger.warning(
            "Security alert (no email provider configured) | to=%s | %s",
            to_email,
            subject,
        )
    except Exception as exc:
        logger.exception("Failed to deliver security alert email: %s", exc)


def send_login_lockout_alert(
    *,
    username: str,
    ip_address: str,
    user_agent: str,
    attempt_count: int,
    freeze_seconds: int,
    triggered_at_ist: str,
    unlock_at_ist: str,
    global_freeze: bool,
) -> None:
    """Dispatch a non-blocking login lockout alert email to the owner."""
    to_email = getattr(settings, "SECURITY_ALERT_EMAIL", "").strip()
    if not to_email:
        return

    freeze_mins = max(1, round(freeze_seconds / 60))
    scope_desc = (
        "Global API Login Freeze + IP + Username"
        if global_freeze
        else "IP + Username"
    )
    subject = (
        f"[SECURITY ALERT] Login frozen for {freeze_mins} mins "
        f"({attempt_count} failed attempts) - Anifa Traders ERP"
    )
    text_body = (
        "Security Alert: Multiple failed login attempts detected.\n\n"
        f"Time (IST):         {triggered_at_ist}\n"
        f"Attempted Username: {username or '<blank>'}\n"
        f"Client IP Address:  {ip_address or '<unknown>'}\n"
        f"User-Agent:         {user_agent or '<unknown>'}\n"
        f"Failed Attempts:    {attempt_count}\n"
        f"Freeze Scope:       {scope_desc}\n"
        f"Frozen Until (IST): {unlock_at_ist}\n\n"
        "Recommended Actions:\n"
        "1. Review the IP and attempted username above.\n"
        "2. Open Django Admin (/admin/) -> Accounts -> Blocked IPs to permanently "
        f"block {ip_address or 'this IP'} if unauthorized.\n"
        "3. If a staff account may be compromised, deactivate the user or reset "
        "their password in Admin (all active sessions are cleared immediately).\n"
        "4. If needed, pause the backend web service in Render.\n"
    )

    thread = threading.Thread(
        target=_deliver_alert_email,
        kwargs={
            "to_email": to_email,
            "subject": subject,
            "text_body": text_body,
        },
        daemon=True,
    )
    thread.start()
