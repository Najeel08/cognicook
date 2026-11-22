"""Email delivery and short-lived, one-use account links."""
import secrets
import smtplib
import ssl
from email.message import EmailMessage
from time import time
from urllib.parse import urlsplit

from flask import current_app, url_for

from extensions import db
from models.account_token import AccountToken
from models.login_session import session_digest


def public_url(endpoint, **values):
    base = current_app.config.get("PUBLIC_BASE_URL", "http://localhost:5000").rstrip("/")
    parsed = urlsplit(base)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in {"", "/"}
            or (parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"})):
        raise RuntimeError("PUBLIC_BASE_URL must be an HTTPS origin (HTTP is allowed only for local development).")
    return base + url_for(endpoint, **values)


def send_account_email(recipient, subject, body):
    config = current_app.config
    if not config.get("SMTP_HOST") or not config.get("SMTP_FROM"):
        raise RuntimeError("SMTP_HOST and SMTP_FROM must be configured.")
    message = EmailMessage()
    message["From"] = config["SMTP_FROM"]
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(body)
    context = ssl.create_default_context()
    use_ssl = config.get("SMTP_USE_SSL", False)
    client_type = smtplib.SMTP_SSL if use_ssl else smtplib.SMTP
    options = {"timeout": 10}
    if use_ssl:
        options["context"] = context
    with client_type(config["SMTP_HOST"], config.get("SMTP_PORT", 587), **options) as client:
        if not use_ssl:
            client.starttls(context=context)
        if config.get("SMTP_USERNAME"):
            client.login(config["SMTP_USERNAME"], config.get("SMTP_PASSWORD", ""))
        client.send_message(message)


def issue_account_link(purpose, **fields):
    token = secrets.token_urlsafe(32)
    endpoint = "verify_account" if purpose == "verify" else "reset_password"
    link = public_url(endpoint, token=token)
    AccountToken.query.filter(AccountToken.expires_at <= time()).delete(synchronize_session=False)
    record = AccountToken(token_hash=session_digest(token), purpose=purpose,
        expires_at=time() + current_app.config.get("ACCOUNT_TOKEN_TTL_SECONDS", 1800), **fields)
    db.session.add(record)
    db.session.commit()
    try:
        send_account_email(record.email, "CogniCook account request",
            f"An account request was made for this email address.\n\n{link}\n\n"
            "Open this link to continue. It expires shortly and can be used once. "
            "If you did not request this, ignore this email.\n")
    except (OSError, smtplib.SMTPException, RuntimeError, ValueError):
        db.session.delete(record)
        db.session.commit()
        current_app.logger.error("security_event=account_email_delivery_failed")
        return False
    return True


def find_account_token(token, purpose):
    digest = session_digest(token)
    if not digest:
        return None
    return AccountToken.query.filter_by(token_hash=digest, purpose=purpose).filter(
        AccountToken.expires_at > time()).first()


def consume_account_token(record):
    # The conditional delete serializes concurrent redemption in the database.
    return AccountToken.query.filter_by(token_hash=record.token_hash).filter(
        AccountToken.expires_at > time()).delete(synchronize_session=False) == 1
