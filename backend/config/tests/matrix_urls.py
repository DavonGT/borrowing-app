from django.urls import include, path
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.constants import STAFF_PERMISSION_CODES
from apps.accounts.permissions import HasCapability, IsActiveAccount
from apps.accounts.tests.test_authorization import OwnedObjectView

handler404 = "config.views.api_not_found"
handler500 = "config.views.api_server_error"


class _MatrixCapabilityView(APIView):
    permission_classes = [IsActiveAccount, HasCapability]

    def get(self, request):
        return Response({"ok": True, "capability": self.required_capability})


urlpatterns = [
    path("administration/", include("apps.administration.urls")),
    path("api/v1/auth/owned/", OwnedObjectView.as_view()),
    path("api/v1/", include("config.api_urls")),
]
for _code in STAFF_PERMISSION_CODES:
    _view = type(
        f"Matrix_{_code}",
        (_MatrixCapabilityView,),
        {"required_capability": _code},
    )
    urlpatterns.append(path(f"api/v1/auth/matrix/{_code.lower()}/", _view.as_view()))
