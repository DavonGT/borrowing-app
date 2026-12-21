from django.test import override_settings
from rest_framework import permissions, serializers
from rest_framework.test import APITestCase
from rest_framework.views import APIView

from config.api_errors import ApiError
from config.pagination import StandardPagination
from config.serializers import StrictSerializer


class DummyCollection(APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        paginator = StandardPagination()
        rows = [{"id": index} for index in range(1, 46)]
        page = paginator.paginate_queryset(rows, request, self)
        return paginator.get_paginated_response(page)


class ProtectedView(APIView):
    def get(self, request):
        return self.response_ok()

    @staticmethod
    def response_ok():
        from rest_framework.response import Response
        return Response({"ok": True})


class ConflictView(APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        raise ApiError(code="QUOTA_EXCEEDED", message="Quota exceeded.", status_code=409)


class StrictBodySerializer(StrictSerializer):
    name = serializers.CharField(max_length=10)


class StrictBodyView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        serializer = StrictBodySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return self.get_response(serializer.validated_data)

    @staticmethod
    def get_response(data):
        from rest_framework.response import Response
        return Response(data)


@override_settings(ROOT_URLCONF="config.tests.urls")
class ApiConventionsTests(APITestCase):
    def test_health_is_public_json_with_headers(self):
        response = self.client.get("/api/v1/health/", HTTP_X_REQUEST_ID="req-123")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})
        self.assertEqual(response["X-Request-ID"], "req-123")
        self.assertEqual(response["Cache-Control"], "no-store")
        self.assertIn("Authorization", response["Vary"])
        self.assertTrue(response.has_header("Date"))

    def test_request_id_is_generated_and_echoed_in_errors(self):
        response = self.client.get("/api/v1/missing/")
        self.assertEqual(response.status_code, 404)
        body = response.json()["error"]
        self.assertEqual(body["code"], "NOT_FOUND")
        self.assertEqual(body["details"], [])
        self.assertEqual(body["request_id"], response["X-Request-ID"])

    def test_pagination_default_and_explicit_page_size(self):
        response = self.client.get("/api/v1/items/")
        body = response.json()
        self.assertEqual(body["count"], 45)
        self.assertEqual(len(body["results"]), 20)
        self.assertIn("page=2", body["next"])
        self.assertIsNone(body["previous"])

        response = self.client.get("/api/v1/items/?page_size=50")
        self.assertEqual(len(response.json()["results"]), 45)
        self.assertIsNone(response.json()["next"])

    def test_page_beyond_last_is_empty_200(self):
        response = self.client.get("/api/v1/items/?page=99")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["results"], [])

    def test_invalid_page_parameters_are_structured_400(self):
        for query, field in [("page_size=51", "query.page_size"),
                             ("page_size=0", "query.page_size"),
                             ("page=0", "query.page")]:
            response = self.client.get(f"/api/v1/items/?{query}")
            self.assertEqual(response.status_code, 400)
            error = response.json()["error"]
            self.assertEqual(error["code"], "INVALID_QUERY_PARAMETER")
            self.assertEqual(error["details"][0]["field"], field)

    def test_malformed_json_and_unknown_and_invalid_fields(self):
        response = self.client.post(
            "/api/v1/strict/", data="{bad", content_type="application/json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "MALFORMED_JSON")

        response = self.client.post(
            "/api/v1/strict/", data={"name": "ok", "extra": 1}, format="json")
        self.assertEqual(response.status_code, 400)
        error = response.json()["error"]
        self.assertEqual(error["code"], "VALIDATION_ERROR")
        self.assertEqual(error["details"][0]["field"], "extra")
        self.assertEqual(error["details"][0]["code"], "UNKNOWN_FIELD")

        response = self.client.post("/api/v1/strict/", data={}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["details"][0]["field"], "name")

    def test_unsupported_media_type(self):
        response = self.client.post(
            "/api/v1/strict/", data="name=ok", content_type="application/x-www-form-urlencoded")
        self.assertEqual(response.status_code, 415)
        self.assertEqual(response.json()["error"]["code"], "UNSUPPORTED_MEDIA_TYPE")

    def test_authentication_method_and_conflict_errors(self):
        response = self.client.get("/api/v1/protected/")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["error"]["code"], "AUTHENTICATION_REQUIRED")

        response = self.client.post("/api/v1/health/", data={}, format="json")
        self.assertEqual(response.status_code, 405)
        self.assertEqual(response.json()["error"]["code"], "METHOD_NOT_ALLOWED")
        self.assertIn("GET", response["Allow"])

        response = self.client.get("/api/v1/conflict/")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "QUOTA_EXCEEDED")
