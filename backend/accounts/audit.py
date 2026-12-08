from datetime import timedelta
import logging
import re

from .models import AuditEvent, LoginAttemptLog, PasswordResetOTP, SignupOTP, SignupSMSLog
from .sms import get_client_ip, valid_ip

logger = logging.getLogger(__name__)

_SENSITIVE_KEY_RE = re.compile(r"(pass|secret|token|code|csrf|cookie|auth|otp)", re.IGNORECASE)


def _sanitize_details(details, depth: int = 0):
    if depth > 4:
        return {}
    if isinstance(details, dict):
        cleaned = {}
        for k, v in details.items():
            key = str(k)[:80]
            if _SENSITIVE_KEY_RE.search(key):
                cleaned[key] = "[REDACTED]"
            else:
                cleaned[key] = _sanitize_details(v, depth + 1)
        return cleaned
    if isinstance(details, (list, tuple)):
        return [_sanitize_details(item, depth + 1) for item in details[:30]]
    if isinstance(details, (int, float, bool)) or details is None:
        return details
    return str(details)[:400]


def record_event(request, action, category, outcome, *, subject="", details=None):
    """Store a verbatim sanitized audit record (30-day rolling retention). Never store secrets."""
    try:
        raw_ip = get_client_ip(request)
        ip = valid_ip(raw_ip) if raw_ip and raw_ip != "unknown" else None
        actor = getattr(request, "user", None)
        if not getattr(actor, "is_authenticated", False):
            actor = None
        user_agent = " ".join(request.META.get("HTTP_USER_AGENT", "").split())[:400]
        safe_details = _sanitize_details(details) if isinstance(details, dict) else {}
        event = AuditEvent.objects.create(
            actor=actor,
            category=category,
            action=action[:80],
            outcome=outcome,
            subject=subject[:100],
            ip_address=ip,
            user_agent=user_agent,
            details=safe_details,
        )
        from django.conf import settings
        prune_every = max(1, int(getattr(settings, "AUDIT_PRUNE_EVERY", 200) or 200))
        if event.pk % prune_every == 0:
            prune_old_events()
    except Exception:
        logger.exception("Could not persist audit event: %s", action)


def prune_old_events(*, retention_days=None, max_events=None):
    """Delete user audit and security logs older than retention_days (default 30 days)."""
    from django.conf import settings
    from django.db.models import Q
    from django.utils import timezone

    retention_days = int(retention_days or getattr(settings, "AUDIT_RETENTION_DAYS", 30) or 30)
    max_events = int(max_events or getattr(settings, "AUDIT_MAX_EVENTS", 250000) or 250000)
    cutoff = timezone.now() - timedelta(days=retention_days)

    deleted_audit, _ = AuditEvent.objects.filter(created_at__lt=cutoff).delete()
    deleted_login, _ = LoginAttemptLog.objects.filter(created_at__lt=cutoff).delete()
    deleted_sms, _ = SignupSMSLog.objects.filter(created_at__lt=cutoff).delete()
    deleted_signup_otp, _ = SignupOTP.objects.filter(
        created_at__lt=cutoff
    ).filter(
        Q(consumed_at__isnull=False) | Q(expires_at__lt=cutoff)
    ).delete()
    deleted_reset_otp, _ = PasswordResetOTP.objects.filter(
        created_at__lt=cutoff
    ).filter(
        Q(consumed_at__isnull=False) | Q(expires_at__lt=cutoff)
    ).delete()

    overflow_count = 0
    keep_boundary = AuditEvent.objects.order_by("-id").values_list("id", flat=True)[max_events - 1:max_events].first()
    if keep_boundary is not None:
        overflow_count, _ = AuditEvent.objects.filter(id__lt=keep_boundary).delete()

    return (
        deleted_audit
        + deleted_login
        + deleted_sms
        + deleted_signup_otp
        + deleted_reset_otp
        + overflow_count
    )
