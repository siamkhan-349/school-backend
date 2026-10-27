"""Contact-form email over the school's own SMTP settings.

Sending happens synchronously inside the request (15s timeout guards a
hung server); the ContactMessage row is always saved first, so a failure
never loses the lead — the error string lands on the row. Nothing here
touches the project-wide EMAIL_* settings.
"""

import logging

from django.core.mail import EmailMultiAlternatives, get_connection

from .crypto import decrypt
from .models import ContactMessage, WebsiteEmailSettings

logger = logging.getLogger(__name__)


def _connection(cfg):
    kwargs = {
        "backend": "django.core.mail.backends.smtp.EmailBackend",
        "host": cfg.host,
        "port": cfg.port or 587,
        "timeout": 15,
    }
    if cfg.username:
        kwargs["username"] = cfg.username
        kwargs["password"] = decrypt(cfg.password)
    if cfg.use_ssl:
        kwargs["use_ssl"] = True
    elif cfg.use_tls:
        kwargs["use_tls"] = True
    return get_connection(**kwargs)


def send_contact_email(msg):
    """Email a ContactMessage via the school SMTP. Returns (sent, error)."""
    cfg = WebsiteEmailSettings.objects.filter(pk=1).first()
    if not cfg or not cfg.host or not cfg.to_email:
        return False, "SMTP not configured"
    body_lines = [
        f"Name: {msg.name}",
        f"Email: {msg.email}",
    ]
    if msg.phone:
        body_lines.append(f"Phone: {msg.phone}")
    if msg.subject:
        body_lines.append(f"Subject: {msg.subject}")
    body_lines += ["", msg.body]
    try:
        email = EmailMultiAlternatives(
            subject=f"[Website] {msg.subject or 'New message'}",
            body="\n".join(body_lines),
            from_email=f"{cfg.from_name} <{cfg.from_email}>" if cfg.from_email else cfg.from_email,
            to=[cfg.to_email],
            reply_to=[msg.email] if cfg.reply_to else [msg.email],
            connection=_connection(cfg),
        )
        email.send(fail_silently=False)
        return True, ""
    except Exception as exc:  # never lose the message — caller stores the error
        logger.warning("Website contact email failed: %s", exc)
        return False, str(exc)[:500]


def send_test_email(cfg, to_email=None):
    """SMTP settings sanity check from the super-admin panel. Returns (sent, error)."""
    if not cfg or not cfg.host:
        return False, "SMTP host is required"
    target = to_email or cfg.to_email
    if not target:
        return False, "Recipient email is required"
    try:
        email = EmailMultiAlternatives(
            subject="[Website] SMTP test",
            body="This is a test email from the school website module. If you can read this, the contact form will deliver.",
            from_email=f"{cfg.from_name} <{cfg.from_email}>" if cfg.from_email else cfg.from_email,
            to=[target],
            connection=_connection(cfg),
        )
        email.send(fail_silently=False)
        return True, ""
    except Exception as exc:
        logger.warning("Website SMTP test failed: %s", exc)
        return False, str(exc)[:500]
