from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.constants import ROLE_ADMIN, ROLE_EXTERNAL_BORROWER, ROLE_STAFF, ROLE_STUDENT
from apps.accounts.models import Account, StaffPermission
from apps.audit.models import AuditEvent
from apps.inventory import codec, services
from apps.inventory.constants import (
    STATE_ARCHIVED,
    STATE_AVAILABLE,
    STATE_BORROWED,
    STATE_DAMAGED,
    STATE_LOST,
    STATE_RESERVED,
    STATE_UNDER_MAINTENANCE,
)
from apps.inventory.models import Equipment, EquipmentIdentifier, EquipmentStateTransition

PASSWORD = "valid-password-123"


class InventoryApiTestBase(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.admin = Account.objects.create_superuser(
            username="admin", full_name="Admin One", password=PASSWORD)
        self.staff_no_perm = Account.objects.create_user(
            username="staff_plain", full_name="Staff Plain", role=ROLE_STAFF, password=PASSWORD)
        self.staff_ops = Account.objects.create_user(
            username="staff_ops", full_name="Staff Ops", role=ROLE_STAFF, password=PASSWORD)
        StaffPermission.objects.create(
            account=self.staff_ops, permission_code="APPROVE_REQUEST",
            granted_by=self.admin)
        self.student = Account.objects.create_user(
            username="student", full_name="Student One", role=ROLE_STUDENT, password=PASSWORD)
        self.external = Account.objects.create_user(
            username="external", full_name="External One",
            role=ROLE_EXTERNAL_BORROWER, password=PASSWORD)
        self.cameras = services.create_category(self.admin, name="Cameras")
        self.tripods = services.create_category(self.admin, name="Tripods")
        self.inactive = services.create_category(self.admin, name="Old Category")
        services.deactivate_category(self.admin, self.inactive.id)

    def as_user(self, account):
        self.client.force_authenticate(user=account)

    def register(self, name="Canon EOS 700D", category=None, condition="GOOD", notes=None,
                 state=None):
        return services.register_equipment(
            self.admin,
            name=name,
            category_id=(category or self.cameras).id,
            initial_condition_code=condition,
            notes=notes,
            description=f"{name} description",
            state=state,
        )

    def active(self, equipment):
        return {
            identifier.identifier_type: identifier.value
            for identifier in EquipmentIdentifier.objects.filter(
                equipment=equipment, status="ACTIVE")
        }

    def assert_error(self, response, status_code, code):
        self.assertEqual(response.status_code, status_code, response.content)
        body = response.json()
        self.assertEqual(body["error"]["code"], code)
        self.assertIn("message", body["error"])
        self.assertIn("details", body["error"])
        self.assertIn("request_id", body["error"])
        return body["error"]


class InventoryAuthenticationTests(InventoryApiTestBase):
    def test_inventory_endpoints_require_authentication(self):
        equipment = self.register()
        requests = [
            ("get", "/api/v1/categories/", None),
            ("get", "/api/v1/equipment/", None),
            ("get", f"/api/v1/equipment/{equipment.id}/", None),
            ("post", "/api/v1/equipment/resolve/", {"code": "ITEM-0001"}),
            ("get", f"/api/v1/equipment/{equipment.id}/state-transitions/", None),
        ]
        for method, path, body in requests:
            with self.subTest(path=path):
                client = APIClient()
                if method == "post":
                    response = client.post(path, body, format="json")
                else:
                    response = client.get(path)
                self.assert_error(response, 401, "AUTHENTICATION_REQUIRED")

    def test_invalid_bearer_token_is_refused(self):
        response = APIClient().get(
            "/api/v1/categories/", HTTP_AUTHORIZATION="Bearer not-a-real-token")
        self.assert_error(response, 401, "INVALID_TOKEN")

    def test_mobile_login_tokens_work_for_borrowers_and_staff_but_not_admin(self):
        for username in ["student", "external", "staff_ops"]:
            with self.subTest(username=username):
                client = APIClient()
                login = client.post(
                    "/api/v1/auth/login/",
                    {"username": username, "password": PASSWORD},
                    format="json",
                )
                self.assertEqual(login.status_code, 200)
                token = login.json()["access_token"]
                response = client.get(
                    "/api/v1/equipment/", HTTP_AUTHORIZATION=f"Bearer {token}")
                self.assertEqual(response.status_code, 200)
        admin_login = APIClient().post(
            "/api/v1/auth/login/", {"username": "admin", "password": PASSWORD}, format="json")
        self.assert_error(admin_login, 403, "ADMIN_MOBILE_NOT_PERMITTED")


class CategoryApiTests(InventoryApiTestBase):
    def test_list_defaults_to_active_sorted_and_paginated(self):
        self.as_user(self.student)
        response = self.client.get("/api/v1/categories/")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["count"], 2)
        self.assertEqual([row["name"] for row in body["results"]], ["Cameras", "Tripods"])
        self.assertEqual(set(body["results"][0]), {"id", "name", "description", "is_active"})
        self.assertTrue(body["results"][0]["is_active"])

    def test_staff_can_include_inactive_but_borrowers_cannot(self):
        self.as_user(self.staff_no_perm)
        response = self.client.get("/api/v1/categories/?include_inactive=true")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [row["name"] for row in response.json()["results"]],
            ["Cameras", "Old Category", "Tripods"],
        )
        self.as_user(self.staff_no_perm)
        default = self.client.get("/api/v1/categories/")
        self.assertNotIn("Old Category",
                         [row["name"] for row in default.json()["results"]])
        for borrower in (self.student, self.external):
            with self.subTest(borrower=borrower.username):
                self.as_user(borrower)
                refused = self.client.get("/api/v1/categories/?include_inactive=true")
                self.assert_error(refused, 403, "PERMISSION_DENIED")

    def test_search_ordering_pagination_and_validation(self):
        for index in range(25):
            services.create_category(self.admin, name=f"Category {index:02d}")
        self.as_user(self.student)
        search = self.client.get("/api/v1/categories/?search=cam")
        self.assertEqual([row["name"] for row in search.json()["results"]], ["Cameras"])
        ordered = self.client.get("/api/v1/categories/?ordering=-name&page_size=50")
        names = [row["name"] for row in ordered.json()["results"]]
        self.assertEqual(names, sorted(names, reverse=True))
        page1 = self.client.get("/api/v1/categories/?page_size=20")
        self.assertEqual(page1.json()["count"], 27)
        self.assertEqual(len(page1.json()["results"]), 20)
        self.assertIsNotNone(page1.json()["next"])
        page2 = self.client.get("/api/v1/categories/?page_size=20&page=2")
        self.assertEqual(len(page2.json()["results"]), 7)
        self.assertIsNotNone(page2.json()["previous"])

        bad_filters = [
            ("?include_inactive=maybe", 400, "VALIDATION_ERROR", "include_inactive"),
            ("?ordering=name,id", 400, "VALIDATION_ERROR", "ordering"),
            (f"?search={'x' * 101}", 400, "VALIDATION_ERROR", "search"),
            ("?unknown=1", 400, "INVALID_QUERY_PARAMETER", "query.unknown"),
            ("?page_size=51", 400, "INVALID_QUERY_PARAMETER", "query.page_size"),
            ("?page=0", 400, "INVALID_QUERY_PARAMETER", "query.page"),
        ]
        for query, status_code, code, field in bad_filters:
            with self.subTest(query=query):
                error = self.assert_error(self.client.get(f"/api/v1/categories/{query}"),
                                          status_code, code)
                self.assertEqual(error["details"][0]["field"], field)


class EquipmentApiTests(InventoryApiTestBase):
    def setUp(self):
        super().setUp()
        self.available = self.register(name="Alpha Camera", category=self.cameras)
        self.maintenance = self.register(
            name="Beta Tripod", category=self.tripods, condition="DAMAGED",
            notes="Leg cracked", state=STATE_UNDER_MAINTENANCE)
        self.archived = self.register(name="Gamma Camera", category=self.cameras)
        services.archive_equipment(self.admin, self.archived.id, reason="Retired")

    def test_default_scope_excludes_archived_and_hides_activity_for_borrowers(self):
        self.as_user(self.student)
        response = self.client.get("/api/v1/equipment/")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["count"], 2)
        self.assertEqual([row["name"] for row in body["results"]],
                         ["Alpha Camera", "Beta Tripod"])
        first = body["results"][0]
        self.assertNotIn("current_activity", first)
        self.assertEqual(first["asset_code"], self.active(self.available)["ASSET_CODE"])
        self.assertEqual(first["active_qr_value"], self.active(self.available)["QR"])
        self.assertEqual(first["category"], {"id": self.cameras.id, "name": "Cameras"})
        self.assertEqual(set(first), {
            "id", "name", "description", "category", "item_kind", "state",
            "initial_condition_code", "notes", "asset_code", "active_qr_value",
            "registered_at", "archived_at", "updated_at",
        })
        self.assertTrue(first["registered_at"].endswith("Z"))
        self.assertTrue(first["updated_at"].endswith("Z"))

    def test_include_archived_requires_admin_and_admin_sees_archived(self):
        for account in (self.student, self.external, self.staff_no_perm, self.staff_ops):
            with self.subTest(account=account.username):
                self.as_user(account)
                refused = self.client.get("/api/v1/equipment/?include_archived=true")
                self.assert_error(refused, 403, "PERMISSION_DENIED")
        self.as_user(self.admin)
        response = self.client.get("/api/v1/equipment/?include_archived=true")
        self.assertEqual(response.status_code, 200)
        names = [row["name"] for row in response.json()["results"]]
        self.assertIn("Gamma Camera", names)
        archived_row = next(row for row in response.json()["results"]
                            if row["name"] == "Gamma Camera")
        self.assertEqual(archived_row["state"], STATE_ARCHIVED)
        self.assertIsNotNone(archived_row["archived_at"])
        # Default scope still excludes archived from admins unless requested.
        default = self.client.get("/api/v1/equipment/")
        self.assertNotIn("Gamma Camera", [row["name"] for row in default.json()["results"]])

    def test_current_activity_visibility(self):
        for account, visible in [
            (self.student, False),
            (self.external, False),
            (self.staff_no_perm, False),
            (self.staff_ops, True),
            (self.admin, True),
        ]:
            with self.subTest(account=account.username):
                self.as_user(account)
                listing = self.client.get("/api/v1/equipment/").json()["results"][0]
                detail = self.client.get(
                    f"/api/v1/equipment/{self.available.id}/").json()
                self.assertEqual("current_activity" in listing, visible)
                self.assertEqual("current_activity" in detail, visible)
                if visible:
                    self.assertIsNone(listing["current_activity"])
                    self.assertIsNone(detail["current_activity"])

    def test_filters_ordering_and_search(self):
        self.as_user(self.staff_ops)
        by_state = self.client.get(
            f"/api/v1/equipment/?state={STATE_AVAILABLE}&state={STATE_UNDER_MAINTENANCE}")
        self.assertEqual(by_state.json()["count"], 2)
        available_only = self.client.get("/api/v1/equipment/?state=AVAILABLE")
        self.assertEqual([row["name"] for row in available_only.json()["results"]],
                         ["Alpha Camera"])
        by_category = self.client.get(f"/api/v1/equipment/?category={self.tripods.id}")
        self.assertEqual([row["name"] for row in by_category.json()["results"]],
                         ["Beta Tripod"])
        by_name = self.client.get("/api/v1/equipment/?search=alpha")
        self.assertEqual([row["name"] for row in by_name.json()["results"]],
                         ["Alpha Camera"])
        asset_code = self.active(self.maintenance)["ASSET_CODE"]
        by_asset = self.client.get(f"/api/v1/equipment/?search={asset_code.lower()}")
        # Asset-code search is exact; lowercase term does not match uppercase stored code.
        self.assertEqual(by_asset.json()["count"], 0)
        exact_asset = self.client.get(f"/api/v1/equipment/?search={asset_code}")
        self.assertEqual([row["name"] for row in exact_asset.json()["results"]],
                         ["Beta Tripod"])
        for ordering, expected_first in [
            ("name", "Alpha Camera"),
            ("-name", "Beta Tripod"),
            ("registered_at", "Alpha Camera"),
            ("-registered_at", "Beta Tripod"),
        ]:
            with self.subTest(ordering=ordering):
                response = self.client.get(f"/api/v1/equipment/?ordering={ordering}")
                self.assertEqual(response.json()["results"][0]["name"], expected_first)

        # Replaced (retired) asset codes are not matched by list search.
        old_asset = self.active(self.available)["ASSET_CODE"]
        services.replace_identifiers(self.admin, self.available.id, reason="Damaged label")
        retired_search = self.client.get(f"/api/v1/equipment/?search={old_asset}")
        self.assertEqual(retired_search.json()["count"], 0)
        new_asset = self.active(self.available)["ASSET_CODE"]
        new_search = self.client.get(f"/api/v1/equipment/?search={new_asset}")
        self.assertEqual(new_search.json()["count"], 1)

    def test_equipment_list_query_validation(self):
        self.as_user(self.student)
        cases = [
            ("?state=MISSING", "VALIDATION_ERROR", "state"),
            ("?category=abc", "VALIDATION_ERROR", "category"),
            ("?include_archived=yes", "VALIDATION_ERROR", "include_archived"),
            ("?ordering=state", "VALIDATION_ERROR", "ordering"),
            (f"?search={'x' * 101}", "VALIDATION_ERROR", "search"),
            ("?bogus=1", "INVALID_QUERY_PARAMETER", "query.bogus"),
            ("?page_size=100", "INVALID_QUERY_PARAMETER", "query.page_size"),
        ]
        for query, code, field in cases:
            with self.subTest(query=query):
                error = self.assert_error(self.client.get(f"/api/v1/equipment/{query}"),
                                          400, code)
                self.assertEqual(error["details"][0]["field"], field)

    def test_equipment_detail_and_not_found(self):
        self.as_user(self.student)
        response = self.client.get(f"/api/v1/equipment/{self.available.id}/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["id"], self.available.id)
        self.assertEqual(response.json()["name"], "Alpha Camera")
        archived = self.client.get(f"/api/v1/equipment/{self.archived.id}/")
        self.assertEqual(archived.status_code, 200)
        self.assertEqual(archived.json()["state"], STATE_ARCHIVED)
        missing = self.client.get("/api/v1/equipment/999999/")
        self.assert_error(missing, 404, "NOT_FOUND")


class ResolveApiTests(InventoryApiTestBase):
    def post_resolve(self, payload):
        return self.client.post("/api/v1/equipment/resolve/", payload, format="json")

    def _item_in_state(self, state, name):
        item = self.register(name=name)
        if state == STATE_RESERVED:
            services.transition_equipment(
                self.admin, item.id, STATE_RESERVED, "REQUEST_APPROVAL")
        elif state == STATE_BORROWED:
            services.transition_equipment(
                self.admin, item.id, STATE_RESERVED, "REQUEST_APPROVAL")
            services.transition_equipment(self.admin, item.id, STATE_BORROWED, "PICKUP")
        elif state == STATE_UNDER_MAINTENANCE:
            services.transition_equipment(
                self.admin, item.id, STATE_UNDER_MAINTENANCE, "ADMIN_CORRECTION",
                reason="Maintenance")
        elif state == STATE_DAMAGED:
            services.transition_equipment(
                self.admin, item.id, STATE_UNDER_MAINTENANCE, "ADMIN_CORRECTION",
                reason="Maintenance")
            services.transition_equipment(
                self.admin, item.id, STATE_DAMAGED, "MAINTENANCE_RESOLUTION", reason="Broken")
        elif state == STATE_LOST:
            services.transition_equipment(
                self.admin, item.id, STATE_RESERVED, "REQUEST_APPROVAL")
            services.transition_equipment(self.admin, item.id, STATE_BORROWED, "PICKUP")
            services.transition_equipment(
                self.admin, item.id, STATE_LOST, "LOSS_DECLARATION", reason="Lost")
        elif state == STATE_ARCHIVED:
            services.archive_equipment(self.admin, item.id, reason="Retired")
        item.refresh_from_db()
        return item

    def test_resolve_valid_qr_and_manual_asset_code(self):
        equipment = self.register()
        identifiers = self.active(equipment)
        self.as_user(self.student)
        for payload, expected_type in [
            ({"code": codec.format_qr_payload(identifiers["QR"])}, "QR"),
            ({"code": codec.format_qr_payload(identifiers["QR"]), "code_type": "QR"}, "QR"),
            ({"code": f"  {identifiers['ASSET_CODE'].lower()}  "}, "ASSET_CODE"),
            ({"code": identifiers["ASSET_CODE"], "code_type": "ASSET_CODE"}, "ASSET_CODE"),
        ]:
            with self.subTest(payload=payload):
                response = self.post_resolve(payload)
                self.assertEqual(response.status_code, 200, response.content)
                body = response.json()
                self.assertEqual(body["classification"], "VALID")
                self.assertEqual(body["code_type"], expected_type)
                self.assertEqual(body["state"], STATE_AVAILABLE)
                self.assertEqual(
                    body["message"], "Registered item is available for a new request.")
                self.assertTrue(body["checked_at"].endswith("Z"))
                self.assertEqual(body["equipment"]["id"], equipment.id)
                self.assertEqual(body["equipment"]["asset_code"], identifiers["ASSET_CODE"])
                self.assertEqual(body["equipment"]["active_qr_value"], identifiers["QR"])
                self.assertNotIn("current_activity", body["equipment"])

    def test_resolve_unknown_malformed_and_state_classifications(self):
        active = self.active(self.register(name="Available Item"))
        self.as_user(self.student)
        unknown = self.post_resolve({"code": f"BORROW:ITEM:{'0' * 32}"})
        self.assertEqual(unknown.status_code, 200)
        self.assertEqual(unknown.json()["classification"], "UNKNOWN")
        self.assertEqual(unknown.json()["code_type"], "QR")
        self.assertIsNone(unknown.json()["equipment"])
        self.assertIsNone(unknown.json()["state"])
        self.assertEqual(
            unknown.json()["message"], "This code is not an active registered identifier.")
        unknown_asset = self.post_resolve({"code": "ITEM-9999"})
        self.assertEqual(unknown_asset.json()["classification"], "UNKNOWN")
        self.assertEqual(unknown_asset.json()["code_type"], "ASSET_CODE")

        malformed_cases = [
            ({"code": "not-a-code"}, "UNKNOWN"),
            ({"code": active["QR"]}, "UNKNOWN"),
            ({"code": f"BORROW:ITEM:{active['QR'].lower()}"}, "QR"),
            ({"code": "ITEM-12"}, "ASSET_CODE"),
            ({"code": "ITEM-0001", "code_type": "QR"}, "QR"),
            ({"code": codec.format_qr_payload(active["QR"]), "code_type": "ASSET_CODE"},
             "ASSET_CODE"),
        ]
        for payload, expected_type in malformed_cases:
            with self.subTest(payload=payload):
                response = self.post_resolve(payload)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["classification"], "MALFORMED")
                self.assertEqual(response.json()["code_type"], expected_type)
                self.assertIsNone(response.json()["equipment"])

        expected_states = [
            (STATE_RESERVED, "UNAVAILABLE"),
            (STATE_UNDER_MAINTENANCE, "UNAVAILABLE"),
            (STATE_DAMAGED, "UNAVAILABLE"),
            (STATE_LOST, "UNAVAILABLE"),
            (STATE_BORROWED, "ALREADY_BORROWED"),
            (STATE_ARCHIVED, "ARCHIVED"),
        ]
        for state, classification in expected_states:
            with self.subTest(state=state):
                item = self._item_in_state(state, f"Item {state}")
                identifiers = self.active(item)
                qr_response = self.post_resolve(
                    {"code": codec.format_qr_payload(identifiers["QR"])})
                asset_response = self.post_resolve({"code": identifiers["ASSET_CODE"]})
                for response in (qr_response, asset_response):
                    self.assertEqual(response.status_code, 200)
                    body = response.json()
                    self.assertEqual(body["classification"], classification)
                    self.assertEqual(body["state"], state)
                    self.assertEqual(body["equipment"]["id"], item.id)

    def test_retired_identifiers_resolve_unknown_and_resolution_has_no_side_effects(self):
        equipment = self.register()
        old = self.active(equipment)
        services.replace_identifiers(self.admin, equipment.id, reason="Label damaged")
        new = self.active(equipment)
        self.as_user(self.student)
        state_before = Equipment.objects.get(pk=equipment.id).state
        transition_count = EquipmentStateTransition.objects.count()
        audit_count = AuditEvent.objects.count()
        for code in (codec.format_qr_payload(old["QR"]), old["ASSET_CODE"]):
            response = self.post_resolve({"code": code})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["classification"], "UNKNOWN")
            self.assertIsNone(response.json()["equipment"])
        self.assertEqual(
            self.post_resolve({"code": codec.format_qr_payload(new["QR"])}).json()
            ["classification"], "VALID")
        self.assertEqual(Equipment.objects.get(pk=equipment.id).state, state_before)
        self.assertEqual(EquipmentStateTransition.objects.count(), transition_count)
        self.assertEqual(AuditEvent.objects.count(), audit_count)

    def test_privileged_current_activity_only_for_operational_staff_or_admin(self):
        equipment = self.register()
        code = self.active(equipment)["ASSET_CODE"]
        for account, visible in [
            (self.student, False),
            (self.staff_no_perm, False),
            (self.staff_ops, True),
            (self.admin, True),
        ]:
            with self.subTest(account=account.username):
                self.as_user(account)
                body = self.post_resolve({"code": code}).json()
                self.assertEqual("current_activity" in body["equipment"], visible)
                if visible:
                    self.assertIsNone(body["equipment"]["current_activity"])

    def test_resolve_body_validation(self):
        self.as_user(self.student)
        bad_payloads = [
            ({}, "VALIDATION_ERROR"),
            ({"code": ""}, "VALIDATION_ERROR"),
            ({"code": "   "}, "VALIDATION_ERROR"),
            ({"code": "x" * 129}, "VALIDATION_ERROR"),
            ({"code": 123}, "VALIDATION_ERROR"),
            ({"code": "ITEM-0001", "code_type": "BOGUS"}, "VALIDATION_ERROR"),
            ({"code": "ITEM-0001", "extra": True}, "VALIDATION_ERROR"),
        ]
        for payload, code in bad_payloads:
            with self.subTest(payload=payload):
                self.assert_error(self.post_resolve(payload), 400, code)
        missing = self.client.post(
            "/api/v1/equipment/resolve/", data="{}", content_type="application/json")
        self.assert_error(missing, 400, "VALIDATION_ERROR")
        malformed = self.client.post(
            "/api/v1/equipment/resolve/", data="{not json",
            content_type="application/json")
        self.assert_error(malformed, 400, "MALFORMED_JSON")
        array_body = self.client.post(
            "/api/v1/equipment/resolve/", data="[]", content_type="application/json")
        self.assert_error(array_body, 400, "MALFORMED_JSON")


class StateTransitionApiTests(InventoryApiTestBase):
    def setUp(self):
        super().setUp()
        self.equipment = self.register(name="History Camera")
        services.archive_equipment(self.admin, self.equipment.id, reason="Retired")

    def test_staff_and_admin_can_read_transition_history_newest_first(self):
        self.as_user(self.staff_no_perm)
        response = self.client.get(
            f"/api/v1/equipment/{self.equipment.id}/state-transitions/")
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["count"], 2)
        newest = body["results"][0]
        oldest = body["results"][1]
        self.assertEqual(set(newest), {
            "id", "equipment_id", "from_state", "to_state", "actor",
            "occurred_at", "source_type", "reason",
        })
        self.assertEqual(newest["from_state"], STATE_AVAILABLE)
        self.assertEqual(newest["to_state"], STATE_ARCHIVED)
        self.assertEqual(newest["source_type"], "ARCHIVAL")
        self.assertEqual(newest["reason"], "Retired")
        self.assertEqual(newest["actor"], {
            "id": self.admin.id,
            "username": "admin",
            "full_name": "Admin One",
            "role": ROLE_ADMIN,
            "borrower_type": "DEPARTMENT_STAFF",
        })
        self.assertTrue(newest["occurred_at"].endswith("Z"))
        self.assertIsNone(oldest["from_state"])
        self.assertEqual(oldest["to_state"], STATE_AVAILABLE)
        self.assertEqual(oldest["source_type"], "REGISTRATION")

        self.as_user(self.admin)
        admin_response = self.client.get(
            f"/api/v1/equipment/{self.equipment.id}/state-transitions/")
        self.assertEqual(admin_response.status_code, 200)

    def test_borrowers_cannot_read_transition_history(self):
        for account in (self.student, self.external):
            with self.subTest(account=account.username):
                self.as_user(account)
                response = self.client.get(
                    f"/api/v1/equipment/{self.equipment.id}/state-transitions/")
                self.assert_error(response, 403, "PERMISSION_DENIED")

    def test_transition_history_ordering_pagination_and_errors(self):
        self.as_user(self.staff_no_perm)
        oldest_first = self.client.get(
            f"/api/v1/equipment/{self.equipment.id}/state-transitions/"
            "?ordering=occurred_at")
        self.assertEqual(oldest_first.status_code, 200)
        self.assertEqual(
            oldest_first.json()["results"][0]["source_type"], "REGISTRATION")
        page = self.client.get(
            f"/api/v1/equipment/{self.equipment.id}/state-transitions/?page_size=1")
        self.assertEqual(page.json()["count"], 2)
        self.assertEqual(len(page.json()["results"]), 1)
        self.assertIsNotNone(page.json()["next"])
        self.assert_error(
            self.client.get(
                f"/api/v1/equipment/{self.equipment.id}/state-transitions/?ordering=id"),
            400, "VALIDATION_ERROR")
        self.assert_error(
            self.client.get("/api/v1/equipment/999999/state-transitions/"),
            404, "NOT_FOUND")
