import logging
import re
import time

from .audit import record_event

logger = logging.getLogger(__name__)


class SecurityAuditMiddleware:
    """Record verbatim API calls and HTML page navigations for 30 days without storing secrets."""

    IGNORED_PREFIXES = ("/css/", "/js/", "/assets/", "/static/", "/media/", "/favicon")
    IGNORED_PATHS = {
        "/admin/jsi18n/",
        "/api/auth/csrf/",
        "/api/auth/me/",
        "/api/auth/login/",
        "/api/auth/logout/",
    }
    PUBLIC_AUTH_PAGES = {"/login.html", "/signup.html", "/consultant-register.html"}

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        start = time.monotonic()
        response = self.get_response(request)
        duration_ms = int(round((time.monotonic() - start) * 1000))
        self._record_response(request, response.status_code, duration_ms=duration_ms)
        return response

    def process_exception(self, request, exception):
        if request.path.startswith("/api/"):
            request._security_audit_exception_recorded = True
            actor = getattr(request, "user", None)
            actor_phone = getattr(actor, "phone", "") if getattr(actor, "is_authenticated", False) else ""
            actor_role = getattr(actor, "role", "") if getattr(actor, "is_authenticated", False) else "anonymous"
            record_event(
                request,
                "server.exception",
                "system",
                "error",
                subject=actor_phone,
                details={
                    "method": request.method,
                    "path": request.path[:240],
                    "query": request.META.get("QUERY_STRING", "")[:240],
                    "exception": type(exception).__name__,
                    "actor_role": actor_role,
                    "actor_phone": actor_phone,
                },
            )
            logger.exception("Unhandled API exception on %s %s", request.method, request.path)
        return None

    def _record_response(self, request, status_code, *, duration_ms=0):
        path = request.path or ""
        if getattr(request, "_security_audit_exception_recorded", False):
            return
        if path in self.IGNORED_PATHS or any(path.startswith(prefix) for prefix in self.IGNORED_PREFIXES):
            return

        is_api = path.startswith("/api/")
        is_page = path == "/" or path.endswith(".html") or path.startswith("/admin/")
        if not is_api and not is_page:
            return

        actor = getattr(request, "user", None)
        is_auth = bool(getattr(actor, "is_authenticated", False))
        actor_phone = getattr(actor, "phone", "") if is_auth else ""
        actor_role = getattr(actor, "role", "") if is_auth else "anonymous"

        if is_page and not is_auth and path not in self.PUBLIC_AUTH_PAGES and status_code < 400:
            return

        query = request.META.get("QUERY_STRING", "")[:240]
        outcome = "success" if status_code < 400 else "denied" if status_code < 500 else "error"

        if is_page:
            category = "navigation"
            action = "admin.view" if path.startswith("/admin/") else "page.view"
            details = {
                "method": request.method,
                "path": path[:240],
                "query": query,
                "status": status_code,
                "referer": request.META.get("HTTP_REFERER", "")[:240],
                "duration_ms": duration_ms,
                "actor_role": actor_role,
                "actor_phone": actor_phone,
            }
            record_event(request, action, category, outcome, subject=actor_phone, details=details)
            return

        if path.startswith("/api/auth/"):
            category = "auth"
        elif path.startswith("/api/manager/"):
            category = "users"
        elif "/study-sessions" in path or "/study-reports" in path:
            category = "schedule"
        elif path.startswith("/api/consultations/"):
            category = "consultation"
        elif path.startswith("/api/blog/"):
            category = "content"
        else:
            category = "security" if status_code in {401, 403, 429} or status_code >= 500 else "system"

        if status_code in {401, 403, 429}:
            category = "security"

        target = re.findall(r"\d+", path)
        subject = actor_phone or (f"target:{target[-1]}" if target else "")
        record_event(
            request,
            f"api.{request.method.lower()}",
            category,
            outcome,
            subject=subject,
            details={
                "method": request.method,
                "path": path[:240],
                "query": query,
                "status": status_code,
                "target_id": target[-1] if target else "",
                "duration_ms": duration_ms,
                "actor_role": actor_role,
                "actor_phone": actor_phone,
            },
        )


class DisableClientCacheMiddleware:
    """Ensure dynamic responses are never cached by CDNs, reverse proxies, or browsers."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if request.path.startswith("/api/") or request.path.startswith("/admin/"):
            response["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0, private"
            response["Pragma"] = "no-cache"
            response["Expires"] = "0"
        return response
