"""Email and text notifications. With no SMTP/Twilio settings, messages go to the log."""

import logging
import smtplib
from email.message import EmailMessage

import httpx

from .config import get_settings
from .models import NotifyBy, User

log = logging.getLogger("commongood.notify")
outbox: list[dict] = []  # recent messages, used by tests and handy when debugging


def send_email(to: str, subject: str, body: str) -> None:
    s = get_settings()
    outbox.append({"kind": "email", "to": to, "subject": subject, "body": body})
    del outbox[:-200]
    if not s.smtp_host:
        log.warning("EMAIL to=%s subject=%s\n%s", to, subject, body)
        return
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = s.mail_from, to, subject
    msg.set_content(body)
    try:
        with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=20) as smtp:
            smtp.starttls()
            if s.smtp_user:
                smtp.login(s.smtp_user, s.smtp_password)
            smtp.send_message(msg)
    except Exception:
        log.exception("email to %s failed", to)


def send_sms(to: str, body: str) -> None:
    s = get_settings()
    outbox.append({"kind": "sms", "to": to, "body": body})
    del outbox[:-200]
    if not s.twilio_account_sid:
        log.warning("SMS to=%s\n%s", to, body)
        return
    try:
        httpx.post(
            f"https://api.twilio.com/2010-04-01/Accounts/{s.twilio_account_sid}/Messages.json",
            auth=(s.twilio_account_sid, s.twilio_auth_token),
            data={"From": s.twilio_from_number, "To": to, "Body": body},
            timeout=20,
        ).raise_for_status()
    except Exception:
        log.exception("sms to %s failed", to)


def notify(user: User, subject: str, body: str, sms_body: str | None = None) -> None:
    """Send using the member's chosen channel(s). Run this as a background task."""
    link = get_settings().base_url
    if user.notify_by in (NotifyBy.email, NotifyBy.both):
        send_email(user.email, f"Common Good: {subject}", f"{body}\n\n{link}\n")
    if user.notify_by in (NotifyBy.sms, NotifyBy.both) and user.phone:
        send_sms(user.phone, f"Common Good: {sms_body or subject} {link}")
