from django.urls import include, path

from apps.accounts.tests.test_authorization import (
    AdminOnlyView,
    CapabilityView,
    OwnedObjectView,
    ReportsView,
)
from config.tests.test_api_conventions import (
    ConflictView,
    DummyCollection,
    ProtectedView,
    StrictBodyView,
)
from config.views import health

handler404 = "config.views.api_not_found"
handler500 = "config.views.api_server_error"

urlpatterns = [
    path("api/v1/health/", health),
    path("api/v1/items/", DummyCollection.as_view()),
    path("api/v1/conflict/", ConflictView.as_view()),
    path("api/v1/strict/", StrictBodyView.as_view()),
    path("api/v1/protected/", ProtectedView.as_view()),
    path("api/v1/auth/admin-only/", AdminOnlyView.as_view()),
    path("api/v1/auth/reports/", ReportsView.as_view()),
    path("api/v1/auth/capability/", CapabilityView.as_view()),
    path("api/v1/auth/owned/", OwnedObjectView.as_view()),
    path("api/v1/", include("config.api_urls")),
]
