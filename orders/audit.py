from .models import AuditLog


def audit(request, shop, action, detail=""):
    """Write one audit-log line. Never raises (logging must not break a sale)."""
    try:
        user = getattr(request, "user", None)
        AuditLog.objects.create(
            shop=shop,
            user=user if user is not None and user.is_authenticated else None,
            action=action,
            detail=str(detail)[:1000],
        )
    except Exception:
        pass
