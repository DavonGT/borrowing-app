"""API request correlation, server Date, and cache-control headers."""

import re
import uuid
from email.utils import formatdate

from django.utils.cache import patch_vary_headers

REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class ApiRequestMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        supplied = request.headers.get("X-Request-ID", "").strip()
        request.request_id = supplied if REQUEST_ID_RE.match(supplied) else str(uuid.uuid4())
        response = self.get_response(request)
        response["X-Request-ID"] = request.request_id
        if request.path.startswith("/api/"):
            response["Date"] = formatdate(usegmt=True)
            response["Cache-Control"] = "no-store"
            patch_vary_headers(response, ("Authorization",))
            expires_at = getattr(request, "auth_expires_at", None)
            if expires_at is not None and not response.has_header("X-Token-Expires-At"):
                from datetime import timezone as dt_timezone
                response["X-Token-Expires-At"] = expires_at.astimezone(dt_timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%SZ")
        return response
