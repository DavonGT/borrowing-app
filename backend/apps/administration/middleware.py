"""Resolve and enforce the administration-interface session for every admin request."""
from __future__ import annotations

from apps.accounts.web_session import resolve_web_account


class AdministrationSessionMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.web_account = None
        if request.path.startswith("/administration/"):
            request.web_account = resolve_web_account(request)
        return self.get_response(request)
