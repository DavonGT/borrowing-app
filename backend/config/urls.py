"""Root URL configuration.

The mobile API lives under /api/v1/; the server-rendered administration surface lives
under /administration/. Product endpoints are added in their milestone tasks.
"""
from django.urls import include, path

handler404 = "config.views.api_not_found"
handler500 = "config.views.api_server_error"

urlpatterns = [
    path("administration/", include("apps.administration.urls")),
    path("api/v1/", include("config.api_urls")),
]
