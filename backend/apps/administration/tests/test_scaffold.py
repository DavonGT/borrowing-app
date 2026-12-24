from django.contrib.staticfiles import finders
from django.test import TestCase
from django.urls import reverse

from apps.accounts.constants import ROLE_ADMIN, ROLE_STAFF
from apps.accounts.models import Account, MfaCredential
from apps.audit.models import AuditEvent


class AdministrationScaffoldTests(TestCase):
    def setUp(self):
        self.admin = Account.objects.create_superuser(
            username="admin", full_name="Admin One", password="valid-password-123")
        MfaCredential.objects.create(
            account=self.admin, secret_encrypted=b"x", confirmed_at=__import__("django.utils.timezone", fromlist=["now"]).now())

    def _admin_client(self):
        session = self.client.session
        session["web_account_id"] = self.admin.id
        from django.utils import timezone
        from datetime import timedelta
        now = timezone.now()
        session["web_login_at"] = now.isoformat()
        session["web_last_seen"] = now.isoformat()
        session["web_mfa_verified"] = True
        session.save()

    def test_login_page_renders_with_local_bootstrap_assets(self):
        response = self.client.get(reverse("administration:login"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "/static/administration/vendor/bootstrap/bootstrap.min.css")
        self.assertContains(response, "/static/administration/vendor/bootstrap/bootstrap.bundle.min.js")
        self.assertNotContains(response, "https://cdn")
        self.assertTemplateUsed(response, "administration/base.html")

    def test_index_requires_authentication_and_renders_for_admin(self):
        response = self.client.get(reverse("administration:index"))
        self.assertEqual(response.status_code, 302)
        self._admin_client()
        response = self.client.get(reverse("administration:index"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "administration/index.html")
        self.assertContains(response, "Manage users")

    def test_bootstrap_assets_are_present_in_staticfiles(self):
        self.assertIsNotNone(finders.find("administration/vendor/bootstrap/bootstrap.min.css"))
        self.assertIsNotNone(finders.find("administration/vendor/bootstrap/bootstrap.bundle.min.js"))

    def test_logout_ends_web_session_clears_session_and_audits(self):
        self._admin_client()
        response = self.client.post(reverse("administration:logout"))
        self.assertRedirects(response, reverse("administration:login"),
                             fetch_redirect_response=False)
        self.assertNotIn("web_account_id", self.client.session)
        self.assertNotIn("web_mfa_verified", self.client.session)

        protected = self.client.get(reverse("administration:index"))
        self.assertEqual(protected.status_code, 302)
        self.assertIn(reverse("administration:login"), protected["Location"])

        event = AuditEvent.objects.get(action="LOGOUT")
        self.assertEqual(event.actor_id, self.admin.id)
        self.assertEqual(event.target_id, self.admin.id)
        self.assertEqual(event.result, "SUCCESS")
        self.assertEqual(event.reason, "WEB_LOGOUT")
