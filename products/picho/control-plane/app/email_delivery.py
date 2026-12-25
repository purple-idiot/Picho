"""SMTP delivery for customer email verification."""
from __future__ import annotations

import os
import smtplib
from email.message import EmailMessage
from urllib.parse import quote


def send_verification_email(recipient: str, token: str) -> None:
    """Send a verification link. Missing SMTP configuration fails closed."""
    host = os.getenv("PICHO_EMAIL_SMTP_HOST", "").strip()
    sender = os.getenv("PICHO_EMAIL_FROM", "").strip()
    base_url = os.getenv("PICHO_PUBLIC_BASE_URL", "").strip().rstrip("/")
    if not host or not sender or not base_url.startswith(("https://", "http://")):
        raise RuntimeError("customer_email_delivery_not_configured")

    port = int(os.getenv("PICHO_EMAIL_SMTP_PORT", "587"))
    username = os.getenv("PICHO_EMAIL_SMTP_USERNAME", "")
    password = os.getenv("PICHO_EMAIL_SMTP_PASSWORD", "")
    use_ssl = os.getenv("PICHO_EMAIL_SMTP_SSL", "false").lower() == "true"
    use_starttls = os.getenv("PICHO_EMAIL_SMTP_STARTTLS", "true").lower() == "true"
    timeout = 10

    # Keep the bearer-like token in the URL fragment so it is not sent in HTTP requests or access logs.
    link = f"{base_url}/api/v1/customers/verify-email#token={quote(token)}"
    message = EmailMessage()
    message["Subject"] = "Verify your Picho Hosting email address"
    message["From"] = sender
    message["To"] = recipient
    message.set_content(
        "Welcome to Picho Hosting. Verify your email address using the link below. "
        "This link expires in 24 hours and can be used once.\n\n"
        f"{link}\n\nIf you did not create this account, you can ignore this message."
    )

    client_class = smtplib.SMTP_SSL if use_ssl else smtplib.SMTP
    with client_class(host, port, timeout=timeout) as client:
        if not use_ssl and use_starttls:
            client.starttls()
        if username:
            client.login(username, password)
        client.send_message(message)



def send_support_notification(recipient: str, subject: str, body: str) -> None:
    """Send one generic support notification through the configured SMTP relay."""
    host = os.getenv("PICHO_EMAIL_SMTP_HOST", "").strip()
    sender = os.getenv("PICHO_EMAIL_FROM", "").strip()
    if not host or not sender:
        raise RuntimeError("customer_email_delivery_not_configured")

    port = int(os.getenv("PICHO_EMAIL_SMTP_PORT", "587"))
    username = os.getenv("PICHO_EMAIL_SMTP_USERNAME", "")
    password = os.getenv("PICHO_EMAIL_SMTP_PASSWORD", "")
    use_ssl = os.getenv("PICHO_EMAIL_SMTP_SSL", "false").lower() == "true"
    use_starttls = os.getenv("PICHO_EMAIL_SMTP_STARTTLS", "true").lower() == "true"

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = recipient
    message.set_content(body)

    client_class = smtplib.SMTP_SSL if use_ssl else smtplib.SMTP
    with client_class(host, port, timeout=10) as client:
        if not use_ssl and use_starttls:
            client.starttls()
        if username:
            client.login(username, password)
        client.send_message(message)


def send_password_reset_email(recipient: str, token: str) -> None:
    """Send a 30-minute reset link; the secret is carried in the URL fragment."""
    host = os.getenv("PICHO_EMAIL_SMTP_HOST", "").strip()
    sender = os.getenv("PICHO_EMAIL_FROM", "").strip()
    base_url = os.getenv("PICHO_PUBLIC_BASE_URL", "").strip().rstrip("/")
    if not host or not sender or not base_url.startswith("https://"):
        raise RuntimeError("customer_email_delivery_not_configured")
    port = int(os.getenv("PICHO_EMAIL_SMTP_PORT", "587"))
    username = os.getenv("PICHO_EMAIL_SMTP_USERNAME", "")
    password = os.getenv("PICHO_EMAIL_SMTP_PASSWORD", "")
    use_ssl = os.getenv("PICHO_EMAIL_SMTP_SSL", "false").lower() == "true"
    use_starttls = os.getenv("PICHO_EMAIL_SMTP_STARTTLS", "true").lower() == "true"
    link = f"{base_url}/api/v1/customers/password-reset#token={quote(token)}"
    message = EmailMessage()
    message["Subject"] = "Reset your Picho Hosting password"
    message["From"] = sender
    message["To"] = recipient
    message.set_content(
        "A password reset was requested for your Picho Hosting account. "
        "Use the one-time link below within 30 minutes.\n\n"
        f"{link}\n\n"
        "After a successful reset, all existing sessions will be signed out. "
        "If you did not request this change, ignore this message."
    )
    client_class = smtplib.SMTP_SSL if use_ssl else smtplib.SMTP
    with client_class(host, port, timeout=10) as client:
        if not use_ssl and use_starttls:
            client.starttls()
        if username:
            client.login(username, password)
        client.send_message(message)
