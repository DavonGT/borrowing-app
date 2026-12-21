"""Versioned mobile API route registry (Phase 1 endpoints are added by domain tasks)."""
from django.urls import include, path

from apps.accounts.views import MeView
from config.views import health

urlpatterns = [
    path("health/", health, name="health"),
    path("auth/", include("apps.accounts.urls")),
    path("me/", MeView.as_view(), name="me"),
    path("", include("apps.inventory.urls")),
    path("", include("apps.borrowing.urls")),
    path("", include("apps.returns.urls")),
    path("", include("apps.audit.urls")),
]
