from datetime import timedelta

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.constants import ROLE_ADMIN, ROLE_STAFF, ROLE_STUDENT
from apps.accounts.models import Account, MfaCredential
from apps.audit.models import AuditEvent
from apps.inventory import services
from apps.inventory.constants import STATE_ARCHIVED, STATE_AVAILABLE
from apps.inventory.models import Category, Equipment, EquipmentIdentifier

PASSWORD = "valid-password-123"


class InventoryAdminTestBase(TestCase):
    def setUp(self):
        self.admin = Account.objects.create_superuser(
            username="admin", full_name="Admin One", password=PASSWORD)
        MfaCredential.objects.create(
            account=self.admin, secret_encrypted=b"x", confirmed_at=timezone.now())
        self.staff = Account.objects.create_user(
            username="staff", full_name="Staff One", role=ROLE_STAFF, password=PASSWORD)
        self.student = Account.objects.create_user(
            username="student", full_name="Student One", role=ROLE_STUDENT, password=PASSWORD)
        self.category = services.create_category(self.admin, name="Cameras")
        self.other_category = services.create_category(self.admin, name="Tripods")

    def login_as(self, account, client=None):
        client = client or self.client
        session = client.session
        now = timezone.now()
        session["web_account_id"] = account.id
        session["web_login_at"] = now.isoformat()
        session["web_last_seen"] = now.isoformat()
        session["web_mfa_verified"] = account.role == ROLE_ADMIN
        session.save()

    def client_for(self, account):
        client = Client()
        self.login_as(account, client=client)
        return client

    def register(self, name="Canon EOS 700D", category=None, condition="GOOD", notes=""):
        return services.register_equipment(
            self.admin,
            name=name,
            description=f"{name} description",
            category_id=(category or self.category).id,
            initial_condition_code=condition,
            notes=notes,
        )

    def active_identifier(self, equipment, identifier_type):
        return EquipmentIdentifier.objects.get(
            equipment=equipment, identifier_type=identifier_type, status="ACTIVE")

    def audit_count(self, action):
        return AuditEvent.objects.filter(action=action).count()


class InventoryAdminAccessTests(InventoryAdminTestBase):
    def test_inventory_pages_require_admin_role(self):
        equipment = self.register()
        category = self.category
        paths = [
            reverse("administration:category_list"),
            reverse("administration:category_new"),
            reverse("administration:category_detail", args=[category.id]),
            reverse("administration:equipment_list"),
            reverse("administration:equipment_new"),
            reverse("administration:equipment_detail", args=[equipment.id]),
            reverse("administration:equipment_label", args=[equipment.id]),
        ]
        for path in paths:
            with self.subTest(path=path):
                anonymous = Client().get(path)
                self.assertEqual(anonymous.status_code, 302)
                self.assertIn(reverse("administration:login"), anonymous["Location"])
                staff_refused = self.client_for(self.staff).get(path)
                self.assertEqual(staff_refused.status_code, 403)
                self.assertTemplateUsed(staff_refused, "administration/forbidden.html")
                student_refused = self.client_for(self.student).get(path)
                self.assertEqual(student_refused.status_code, 302)
                self.assertIn(reverse("administration:login"), student_refused["Location"])

        admin_client = self.client_for(self.admin)
        for path in paths:
            with self.subTest(admin_path=path):
                self.assertEqual(admin_client.get(path).status_code, 200)

    def test_batch_labels_requires_post_and_admin_role(self):
        equipment = self.register()
        url = reverse("administration:equipment_labels_batch")
        self.assertEqual(Client().get(url).status_code, 302)
        admin_client = self.client_for(self.admin)
        self.assertEqual(admin_client.get(url).status_code, 405)
        staff_client = self.client_for(self.staff)
        self.assertEqual(
            staff_client.post(url, {"equipment_id": [equipment.id]}).status_code, 403)


class InventoryCategoryAdminTests(InventoryAdminTestBase):
    def setUp(self):
        super().setUp()
        self.login_as(self.admin)

    def test_create_update_deactivate_category_with_audit(self):
        response = self.client.post(reverse("administration:category_new"), {
            "name": "Audio",
            "description": "Recorders and microphones",
        })
        category = Category.objects.get(name="Audio")
        self.assertRedirects(
            response, reverse("administration:category_detail", args=[category.id]),
            fetch_redirect_response=False)
        self.assertEqual(category.description, "Recorders and microphones")
        self.assertEqual(
            AuditEvent.objects.filter(action="CATEGORY_CREATED", target_id=category.id).count(),
            1)

        detail_url = reverse("administration:category_detail", args=[category.id])
        updated = self.client.post(detail_url, {
            "action": "update", "name": "Audio Gear", "description": "Updated",
        })
        self.assertRedirects(updated, detail_url, fetch_redirect_response=False)
        category.refresh_from_db()
        self.assertEqual(category.name, "Audio Gear")
        self.assertEqual(
            AuditEvent.objects.filter(action="CATEGORY_RENAMED", target_id=category.id).count(),
            1)

        deactivated = self.client.post(detail_url, {
            "action": "deactivate", "reason": "No longer used",
        })
        self.assertRedirects(deactivated, detail_url, fetch_redirect_response=False)
        category.refresh_from_db()
        self.assertFalse(category.is_active)
        self.assertEqual(
            AuditEvent.objects.filter(
                action="CATEGORY_DEACTIVATED", target_id=category.id).count(),
            1)

    def test_list_and_category_validation_errors(self):
        self.assertContains(self.client.get(reverse("administration:category_list")), "Cameras")
        duplicate = self.client.post(reverse("administration:category_new"), {"name": "cameras"})
        self.assertEqual(duplicate.status_code, 400)
        self.assertContains(duplicate, "already exists", status_code=400)
        invalid = self.client.post(reverse("administration:category_new"), {"name": "   "})
        self.assertEqual(invalid.status_code, 400)
        detail_url = reverse("administration:category_detail", args=[self.category.id])
        unknown = self.client.post(detail_url, {"action": "bogus"})
        self.assertEqual(unknown.status_code, 400)
        self.assertContains(unknown, "Unknown action.", status_code=400)
        self.assertEqual(Category.objects.count(), 2)


class InventoryEquipmentAdminTests(InventoryAdminTestBase):
    def setUp(self):
        super().setUp()
        self.login_as(self.admin)

    def test_list_search_filters_and_archive_scope(self):
        alpha = self.register(name="Alpha Camera", category=self.category)
        beta = self.register(name="Beta Tripod", category=self.other_category)
        archived = self.register(name="Gamma Camera", category=self.category)
        services.archive_equipment(self.admin, archived.id, reason="Retired")
        beta_asset = self.active_identifier(beta, "ASSET_CODE").value

        listing = self.client.get(reverse("administration:equipment_list"))
        self.assertContains(listing, "Alpha Camera")
        self.assertContains(listing, "Beta Tripod")
        self.assertNotContains(listing, "Gamma Camera")

        self.assertContains(
            self.client.get(reverse("administration:equipment_list"),
                            {"search": "alpha"}),
            "Alpha Camera")
        self.assertNotContains(
            self.client.get(reverse("administration:equipment_list"),
                            {"search": "alpha"}),
            "Beta Tripod")
        by_asset = self.client.get(reverse("administration:equipment_list"),
                                   {"search": beta_asset})
        self.assertContains(by_asset, "Beta Tripod")
        self.assertNotContains(by_asset, "Alpha Camera")
        self.assertNotContains(
            self.client.get(reverse("administration:equipment_list"),
                            {"search": beta_asset.lower()}),
            "Beta Tripod")
        self.assertContains(
            self.client.get(reverse("administration:equipment_list"),
                            {"state": STATE_AVAILABLE, "category": self.category.id}),
            "Alpha Camera")
        self.assertNotContains(
            self.client.get(reverse("administration:equipment_list"),
                            {"category": self.other_category.id}),
            "Alpha Camera")
        with_archived = self.client.get(reverse("administration:equipment_list"),
                                        {"include_archived": "1"})
        self.assertContains(with_archived, "Gamma Camera")

        # Retired asset codes are not matched by admin search.
        old_asset = self.active_identifier(alpha, "ASSET_CODE").value
        services.replace_identifiers(self.admin, alpha.id, reason="Damaged label")
        retired = self.client.get(reverse("administration:equipment_list"),
                                  {"search": old_asset})
        self.assertNotContains(retired, "Alpha Camera")

    def test_register_equipment_and_validation_errors(self):
        url = reverse("administration:equipment_new")
        response = self.client.post(url, {
            "name": "New Camera",
            "description": "Body only",
            "category": str(self.category.id),
            "initial_condition_code": "GOOD",
            "notes": "",
        })
        equipment = Equipment.objects.get(name="New Camera")
        self.assertRedirects(
            response, reverse("administration:equipment_detail", args=[equipment.id]),
            fetch_redirect_response=False)
        self.assertEqual(equipment.state, STATE_AVAILABLE)
        self.assertEqual(self.audit_count("EQUIPMENT_REGISTERED"), 1)
        self.assertTrue(EquipmentIdentifier.objects.filter(
            equipment=equipment, identifier_type="QR", status="ACTIVE").exists())

        invalid = self.client.post(url, {
            "name": "",
            "description": "",
            "category": str(self.category.id),
            "initial_condition_code": "GOOD",
            "notes": "",
        })
        self.assertEqual(invalid.status_code, 400)
        self.assertContains(invalid, "This field is required.", status_code=400)
        missing_notes = self.client.post(url, {
            "name": "Broken Tripod",
            "description": "",
            "category": str(self.category.id),
            "initial_condition_code": "DAMAGED",
            "notes": "",
        })
        self.assertEqual(missing_notes.status_code, 400)
        self.assertEqual(Equipment.objects.count(), 1)

    def test_detail_update_archive_confirmation_and_identifier_replacement(self):
        equipment = self.register(name="Editable Camera")
        url = reverse("administration:equipment_detail", args=[equipment.id])
        updated = self.client.post(url, {
            "action": "update",
            "name": "Renamed Camera",
            "description": "Updated description",
            "category": str(self.other_category.id),
            "notes": "Good condition",
        })
        self.assertRedirects(updated, url, fetch_redirect_response=False)
        equipment.refresh_from_db()
        self.assertEqual(equipment.name, "Renamed Camera")
        self.assertEqual(equipment.category_id, self.other_category.id)
        self.assertEqual(self.audit_count("EQUIPMENT_MODIFIED"), 1)

        unconfirmed = self.client.post(url, {"action": "archive", "reason": "Old"})
        self.assertEqual(unconfirmed.status_code, 400)
        self.assertContains(unconfirmed, "Confirm", status_code=400)
        equipment.refresh_from_db()
        self.assertEqual(equipment.state, STATE_AVAILABLE)

        qr = self.active_identifier(equipment, "QR").value
        asset = self.active_identifier(equipment, "ASSET_CODE").value
        unconfirmed_replace = self.client.post(url, {
            "action": "replace_identifiers",
            "reason": "Damaged label",
            "expected_qr_value": qr,
            "expected_asset_code": asset,
        })
        self.assertEqual(unconfirmed_replace.status_code, 400)
        self.assertEqual(self.audit_count("IDENTIFIER_REPLACED"), 0)

        stale = self.client.post(url, {
            "action": "replace_identifiers",
            "reason": "Damaged label",
            "expected_qr_value": "0" * 32,
            "expected_asset_code": asset,
            "confirm_replace": "1",
        })
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(self.audit_count("IDENTIFIER_REPLACED"), 0)

        replaced = self.client.post(url, {
            "action": "replace_identifiers",
            "reason": "Damaged label",
            "expected_qr_value": qr,
            "expected_asset_code": asset,
            "confirm_replace": "1",
        })
        self.assertRedirects(replaced, url, fetch_redirect_response=False)
        self.assertNotEqual(self.active_identifier(equipment, "QR").value, qr)
        self.assertEqual(self.audit_count("IDENTIFIER_REPLACED"), 1)

        archived = self.client.post(url, {
            "action": "archive", "reason": "Retired unit", "confirm_archive": "1",
        })
        self.assertRedirects(archived, url, fetch_redirect_response=False)
        equipment.refresh_from_db()
        self.assertEqual(equipment.state, STATE_ARCHIVED)
        self.assertEqual(self.audit_count("EQUIPMENT_ARCHIVED"), 1)

    def test_label_download_batch_and_archived_refusal(self):
        first = self.register(name="Label One")
        second = self.register(name="Label Two")
        label_url = reverse("administration:equipment_label", args=[first.id])
        response = self.client.get(label_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        asset = self.active_identifier(first, "ASSET_CODE").value
        self.assertEqual(
            response["Content-Disposition"], f'attachment; filename="{asset}.pdf"')
        self.assertTrue(response.content.startswith(b"%PDF-1.4"))
        self.assertEqual(self.client.head(label_url).status_code, 200)
        self.assertEqual(self.client.post(label_url).status_code, 405)

        batch_url = reverse("administration:equipment_labels_batch")
        batch = self.client.post(batch_url, {"equipment_id": [first.id, second.id]})
        self.assertEqual(batch.status_code, 200)
        self.assertEqual(batch["Content-Type"], "application/pdf")
        self.assertEqual(batch["Content-Disposition"],
                         'attachment; filename="equipment-labels.pdf"')
        self.assertEqual(batch.content.count(b"/Type /Page "), 2)

        empty = self.client.post(batch_url, {})
        self.assertRedirects(
            empty, reverse("administration:equipment_list"), fetch_redirect_response=False)
        invalid = self.client.post(batch_url, {"equipment_id": ["not-an-id"]})
        self.assertRedirects(
            invalid, reverse("administration:equipment_list"), fetch_redirect_response=False)

        services.archive_equipment(self.admin, first.id, reason="Retired")
        refused_label = self.client.get(label_url)
        self.assertEqual(refused_label.status_code, 409)
        self.assertContains(refused_label, "archived", status_code=409)
        self.assertEqual(refused_label["Content-Type"], "text/html; charset=utf-8")
