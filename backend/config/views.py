"""Minimal public API health endpoint and JSON fallback handlers."""

from django.db import DatabaseError, connection
from django.http import HttpResponseNotFound
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from config.api_errors import error_response


@api_view(["GET"])
@authentication_classes([])
@permission_classes([AllowAny])
def health(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except DatabaseError:
        return error_response(request, "SERVICE_UNAVAILABLE", "Service is temporarily unavailable.", 503)
    return Response({"status": "ok"})


def api_not_found(request, exception):
    if request.path.startswith("/api/"):
        return error_response(request, "NOT_FOUND", "Resource was not found.", 404)
    return HttpResponseNotFound()


def api_server_error(request):
    return error_response(request, "INTERNAL_ERROR", "An unexpected error occurred.", 500)
