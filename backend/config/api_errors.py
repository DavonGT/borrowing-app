"""API error envelope and DRF exception handling (API_SPECIFICATION.md §8)."""

from django.http import JsonResponse
from rest_framework import exceptions, status
from rest_framework.response import Response


class ApiError(exceptions.APIException):
    """Base error carrying a stable API error code and optional details."""

    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "VALIDATION_ERROR"
    default_detail = "Request could not be processed."

    def __init__(self, code=None, message=None, details=None, status_code=None, headers=None):
        self.api_code = code or self.default_code
        self.api_message = message or str(self.default_detail)
        self.api_details = details or []
        if status_code is not None:
            self.status_code = status_code
        self.auth_header = None
        self.headers = {}
        super().__init__(self.api_message)
        if headers:
            self.headers.update(headers)
            for key, value in headers.items():
                self.headers[key] = value


def request_id_for(request):
    return getattr(request, "request_id", None) or "unknown"


def error_payload(code, message, details, request_id):
    return {
        "error": {
            "code": code,
            "message": message,
            "details": details,
            "request_id": request_id,
        }
    }


def error_response(request, code, message, status_code, details=None, headers=None):
    response = JsonResponse(
        error_payload(code, message, details or [], request_id_for(request)),
        status=status_code,
        json_dumps_params={"ensure_ascii": False},
    )
    for key, value in (headers or {}).items():
        response[key] = value
    return response


def _field_details(data):
    details = []
    if isinstance(data, dict):
        for field, messages in data.items():
            details.extend(_messages_for(field, messages))
    elif isinstance(data, list):
        details.extend(_messages_for(None, data))
    return details


def _messages_for(field, messages):
    if isinstance(messages, dict):
        details = []
        for nested, nested_messages in messages.items():
            dotted = f"{field}.{nested}" if field else str(nested)
            details.extend(_messages_for(dotted, nested_messages))
        return details
    if isinstance(messages, (list, tuple)):
        result = []
        for item in messages:
            result.extend(_messages_for(field, item))
        return result
    code = getattr(messages, "code", "INVALID")
    return [{
        "field": field,
        "code": str(code).upper() if isinstance(code, str) else "INVALID",
        "message": str(messages),
    }]


def api_exception_handler(exc, context):
    from rest_framework.views import exception_handler as drf_exception_handler

    request = context.get("request")
    if request is None:
        request = context.get("view").request

    if isinstance(exc, ApiError):
        response = Response(
            error_payload(exc.api_code, exc.api_message, exc.api_details, request_id_for(request)),
            status=exc.status_code,
        )
        for key, value in exc.headers.items():
            response[key] = value
        return response

    response = drf_exception_handler(exc, context)
    if response is None:
        return None

    if isinstance(exc, exceptions.ParseError):
        code, message, details = "MALFORMED_JSON", "Request body is not valid JSON.", []
    elif isinstance(exc, exceptions.UnsupportedMediaType):
        code, message, details = "UNSUPPORTED_MEDIA_TYPE", "Only application/json is accepted.", []
    elif isinstance(exc, exceptions.NotAuthenticated) or isinstance(exc, exceptions.AuthenticationFailed):
        code, message, details = "AUTHENTICATION_REQUIRED", "Authentication is required.", []
        response.status_code = 401
    elif isinstance(exc, exceptions.PermissionDenied):
        if not request.headers.get("Authorization") and getattr(request, "successful_authenticator", None) is None:
            code, message, details = "AUTHENTICATION_REQUIRED", "Authentication is required.", []
            response.status_code = 401
        else:
            detail = exc.detail
            detail_code = getattr(detail, "code", None)
            code_map = {
                "admin_required": ("ADMIN_REQUIRED", "Administrator access is required."),
                "account_inactive": ("ACCOUNT_INACTIVE", "Account is not active."),
                "object_access_denied": ("OBJECT_ACCESS_DENIED", "You do not have access to this record."),
            }
            if detail_code in code_map:
                code, message = code_map[detail_code]
            else:
                code, message = "PERMISSION_DENIED", "You do not have permission to perform this action."
            details = []
    elif isinstance(exc, exceptions.NotFound):
        code, message, details = "NOT_FOUND", "Resource was not found.", []
    elif isinstance(exc, exceptions.MethodNotAllowed):
        code, message, details = "METHOD_NOT_ALLOWED", "Method is not allowed for this endpoint.", []
    elif isinstance(exc, exceptions.ValidationError):
        code, message = "VALIDATION_ERROR", "Request validation failed."
        details = _field_details(exc.detail)
        if isinstance(exc.detail, dict) and "code" in exc.detail and "message" in exc.detail:
            code = str(exc.detail["code"])
            message = str(exc.detail["message"])
            details = exc.detail.get("details", [])
    else:
        code, message = "VALIDATION_ERROR", "Request could not be processed."
        details = _field_details(getattr(exc, "detail", []))

    payload = error_payload(code, message, details, request_id_for(request))
    response.data = payload
    return response
