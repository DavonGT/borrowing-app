from unittest import mock

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from apps.accounts.constants import ROLE_ADMIN, ROLE_STAFF, ROLE_STUDENT
from apps.accounts.models import Account
from apps.audit.models import AuditEvent
from apps.inventory import codec, services
from apps.inventory.constants import (
    IDENTIFIER_ACTIVE,
    IDENTIFIER_ASSET_CODE,
    IDENTIFIER_QR,
    IDENTIFIER_RETIRED,
    STATE_ARCHIVED,
    STATE_AVAILABLE,
    STATE_BORROWED,
    STATE_DAMAGED,
    STATE_LOST,
    STATE_RESERVED,
    STATE_UNDER_MAINTENANCE,
)
from apps.inventory.models import (
    AssetCodeSequence,
    Category,
    Equipment,
    EquipmentIdentifier,
    EquipmentStateTransition,
)
from config.api_errors import ApiError

PASSWORD = "valid-password-123"


class InventoryServiceTestBase(TestCase):
    def setUp(self):
        self.admin = Account.objects.create_superuser(
            username="admin", full_name="Admin One", password=PASSWORD)
        self.staff = Account.objects.create_user(
            username="staff", full_name="Staff One", role=ROLE_STAFF, password=PASSWORD)
        self.student = Account.objects.create_user(
            username="student", full_name="Student One", role=ROLE_STUDENT, password=PASSWORD)
        self.category = services.create_category(
            self.admin, name="Cameras", description="DSLR and mirrorless bodies")

    def register(self, **overrides):
        values = {
            "name": "Canon EOS 700D",
            "category_id": self.category.id,
            "initial_condition_code": "GOOD",
            "description": "DSLR body",
            "notes": None,
        }
        values.update(overrides)
        return services.register_equipment(self.admin, **values)

    def active_identifiers(self, equipment):
        return {
            identifier.identifier_type: identifier
            for identifier in EquipmentIdentifier.objects.filter(
                equipment=equipment, status=IDENTIFIER_ACTIVE)
        }

    def assert_api_error(self, code, status_code, callback, *args, **kwargs):
        with self.assertRaises(ApiError) as caught:
            callback(*args, **kwargs)
        self.assertEqual(caught.exception.api_code, code)
        self.assertEqual(caught.exception.status_code, status_code)
        return caught.exception


class CategoryServiceTests(InventoryServiceTestBase):
    def test_create_trims_fields_and_writes_audit(self):
        category = services.create_category(
            self.admin, name="  Tripods  ", description="  Supports  ", request_id="req-cat")
        self.assertEqual(category.name, "Tripods")
        self.assertEqual(category.description, "Supports")
        event = AuditEvent.objects.get(action="CATEGORY_CREATED", target_id=category.id)
        self.assertEqual(event.actor_id, self.admin.id)
        self.assertEqual(event.target_type, "CATEGORY")
        self.assertEqual(event.after_values["name"], "Tripods")
        self.assertEqual(event.request_correlation_id, "req-cat")

    def test_duplicate_category_name_is_case_insensitive(self):
        self.assert_api_error(
            "VALIDATION_ERROR", 400, services.create_category, self.admin, name="cameras")
        self.assertEqual(Category.objects.count(), 1)
        self.assertFalse(AuditEvent.objects.filter(action="CATEGORY_CREATED").count() > 1)

    def test_rename_and_deactivate_are_audited_with_before_after(self):
        renamed = services.update_category(
            self.admin, self.category.id, name="Optics", description="Lenses and bodies")
        self.assertEqual(renamed.name, "Optics")
        renamed.refresh_from_db()
        event = AuditEvent.objects.get(action="CATEGORY_RENAMED", target_id=self.category.id)
        self.assertEqual(event.before_values["name"], "Cameras")
        self.assertEqual(event.after_values["name"], "Optics")
        self.assertEqual(event.before_values["description"], "DSLR and mirrorless bodies")
        self.assertEqual(event.after_values["description"], "Lenses and bodies")

        # No-op edit writes no audit event.
        services.update_category(self.admin, self.category.id, name="Optics",
                                 description="Lenses and bodies")
        self.assertEqual(AuditEvent.objects.filter(action="CATEGORY_RENAMED").count(), 1)

        deactivated = services.deactivate_category(
            self.admin, self.category.id, reason="No longer stocked")
        self.assertFalse(deactivated.is_active)
        de_event = AuditEvent.objects.get(
            action="CATEGORY_DEACTIVATED", target_id=self.category.id)
        self.assertEqual(de_event.before_values, {"is_active": True})
        self.assertEqual(de_event.after_values, {"is_active": False})
        self.assertEqual(de_event.reason, "No longer stocked")
        # Deactivating twice does not duplicate the audit trail.
        services.deactivate_category(self.admin, self.category.id)
        self.assertEqual(
            AuditEvent.objects.filter(action="CATEGORY_DEACTIVATED").count(), 1)

    def test_inactive_category_cannot_be_newly_assigned_but_existing_assignment_survives(self):
        equipment = self.register()
        active_category = services.create_category(self.admin, name="Lenses")
        other = self.register(name="Nikon D5600", category_id=active_category.id)
        services.deactivate_category(self.admin, self.category.id)
        # Existing item keeps its category and can be edited without changing category.
        updated = services.update_equipment(
            self.admin, equipment.id, name="Canon EOS 700D Kit")
        self.assertEqual(updated.category_id, self.category.id)
        # Assigning the inactive category to a different item is refused.
        self.assert_api_error(
            "VALIDATION_ERROR", 400, services.update_equipment, self.admin, other.id,
            category_id=self.category.id)
        # New registration into the inactive category is refused.
        self.assert_api_error(
            "VALIDATION_ERROR", 400, services.register_equipment, self.admin,
            name="New Camera", category_id=self.category.id, initial_condition_code="GOOD")

    def test_category_capability_and_authentication(self):
        self.assert_api_error(
            "ADMIN_REQUIRED", 403, services.create_category, self.staff, name="Staff Cat")
        self.assert_api_error(
            "ADMIN_REQUIRED", 403, services.update_category, self.staff, self.category.id,
            name="Changed")
        self.assert_api_error(
            "ADMIN_REQUIRED", 403, services.deactivate_category, self.staff, self.category.id)
        self.assert_api_error(
            "AUTHENTICATION_REQUIRED", 401, services.create_category, None, name="No Actor")
        self.assert_api_error(
            "NOT_FOUND", 404, services.update_category, self.admin, 999999, name="Missing")


class RegistrationServiceTests(InventoryServiceTestBase):
    def test_good_registration_issues_qr_and_asset_code_atomically(self):
        equipment = self.register()
        self.assertEqual(equipment.state, STATE_AVAILABLE)
        self.assertEqual(equipment.item_kind, "SERIALIZED")
        self.assertEqual(equipment.registered_by_id, self.admin.id)
        identifiers = self.active_identifiers(equipment)
        self.assertEqual(set(identifiers), {IDENTIFIER_QR, IDENTIFIER_ASSET_CODE})
        qr = identifiers[IDENTIFIER_QR]
        asset = identifiers[IDENTIFIER_ASSET_CODE]
        self.assertRegex(qr.value, r"^[0-9A-F]{32}$")
        # UUIDv4 shape: version nibble 4 and RFC 4122 variant nibble.
        self.assertEqual(qr.value[12], "4")
        self.assertIn(qr.value[16], "89AB")
        self.assertEqual(asset.value, "ITEM-0001")
        self.assertEqual(asset.issued_by_id, self.admin.id)
        self.assertEqual(asset.issued_at, equipment.registered_at)
        payload = codec.format_qr_payload(qr.value)
        self.assertEqual(payload, f"BORROW:ITEM:{qr.value}")
        self.assertEqual(len(payload), 44)

        transitions = list(EquipmentStateTransition.objects.filter(equipment=equipment))
        self.assertEqual(len(transitions), 1)
        transition = transitions[0]
        self.assertIsNone(transition.from_state)
        self.assertEqual(transition.to_state, STATE_AVAILABLE)
        self.assertEqual(transition.source_type, "REGISTRATION")
        self.assertEqual(transition.actor_id, self.admin.id)

        event = AuditEvent.objects.get(action="EQUIPMENT_REGISTERED", target_id=equipment.id)
        self.assertEqual(event.target_type, "EQUIPMENT")
        self.assertEqual(event.actor_id, self.admin.id)
        self.assertEqual(event.before_values, None)
        self.assertEqual(event.after_values["asset_code"], "ITEM-0001")
        self.assertEqual(event.after_values["active_qr_value"], qr.value)
        self.assertEqual(event.after_values["state"], STATE_AVAILABLE)
        self.assertIsNone(event.request_correlation_id)

        # The identifiers are never derived from descriptive fields.
        self.assertNotIn(equipment.name, qr.value)
        self.assertNotIn(self.category.name, qr.value)

    def test_non_good_condition_requires_notes_and_starts_under_maintenance(self):
        self.assert_api_error(
            "VALIDATION_ERROR", 400, services.register_equipment, self.admin,
            name="Damaged Tripod", category_id=self.category.id,
            initial_condition_code="DAMAGED", notes="  ")
        self.assertEqual(Equipment.objects.count(), 0)
        self.assertEqual(AssetCodeSequence.objects.get(pk=1).last_value, 0)
        self.assertFalse(AuditEvent.objects.filter(action="EQUIPMENT_REGISTERED").exists())

        equipment = self.register(
            name="Damaged Tripod", initial_condition_code="DAMAGED",
            notes="One leg cracked", state=STATE_UNDER_MAINTENANCE)
        self.assertEqual(equipment.state, STATE_UNDER_MAINTENANCE)
        self.assertEqual(equipment.notes, "One leg cracked")
        transition = EquipmentStateTransition.objects.get(equipment=equipment)
        self.assertEqual(transition.to_state, STATE_UNDER_MAINTENANCE)
        # State can be omitted; it is derived from the intake condition.
        derived = self.register(
            name="Incomplete Kit", initial_condition_code="INCOMPLETE",
            notes="Missing charger", state=None)
        self.assertEqual(derived.state, STATE_UNDER_MAINTENANCE)

    def test_direct_registration_into_forbidden_states_is_refused(self):
        for state in [STATE_BORROWED, STATE_RESERVED, STATE_LOST, STATE_ARCHIVED]:
            with self.subTest(state=state):
                self.assert_api_error(
                    "VALIDATION_ERROR", 400, services.register_equipment, self.admin,
                    name="Forbidden Intake", category_id=self.category.id,
                    initial_condition_code="GOOD", state=state)
        self.assertEqual(Equipment.objects.count(), 0)
        self.assertEqual(AuditEvent.objects.filter(action="EQUIPMENT_REGISTERED").count(), 0)

    def test_registration_validates_category_condition_and_actor(self):
        self.assert_api_error(
            "VALIDATION_ERROR", 400, services.register_equipment, self.admin,
            name="", category_id=self.category.id, initial_condition_code="GOOD")
        self.assert_api_error(
            "VALIDATION_ERROR", 400, services.register_equipment, self.admin,
            name="Bad Condition", category_id=self.category.id,
            initial_condition_code="BROKEN")
        self.assert_api_error(
            "VALIDATION_ERROR", 400, services.register_equipment, self.admin,
            name="No Category", category_id=999999, initial_condition_code="GOOD")
        self.assert_api_error(
            "VALIDATION_ERROR", 400, services.register_equipment, self.admin,
            name="Bad Category", category_id="not-an-id", initial_condition_code="GOOD")
        self.assert_api_error(
            "ADMIN_REQUIRED", 403, services.register_equipment, self.staff,
            name="Staff Item", category_id=self.category.id, initial_condition_code="GOOD")
        self.assert_api_error(
            "AUTHENTICATION_REQUIRED", 401, services.register_equipment, None,
            name="No Actor", category_id=self.category.id, initial_condition_code="GOOD")

    def test_asset_code_sequence_increments_and_survives_failed_validation(self):
        first = self.register()
        self.assert_api_error(
            "VALIDATION_ERROR", 400, services.register_equipment, self.admin,
            name="", category_id=self.category.id, initial_condition_code="GOOD")
        second = self.register(name="Second Camera")
        self.assertEqual(
            self.active_identifiers(first)[IDENTIFIER_ASSET_CODE].value, "ITEM-0001")
        self.assertEqual(
            self.active_identifiers(second)[IDENTIFIER_ASSET_CODE].value, "ITEM-0002")

    def test_registration_rolls_back_equipment_identifiers_sequence_and_audit_on_failure(self):
        sequence_before = AssetCodeSequence.objects.get(pk=1).last_value
        with mock.patch(
            "apps.inventory.services.create_event", side_effect=RuntimeError("audit down")
        ):
            with self.assertRaises(RuntimeError):
                self.register()
        self.assertEqual(Equipment.objects.count(), 0)
        self.assertEqual(EquipmentIdentifier.objects.count(), 0)
        self.assertEqual(EquipmentStateTransition.objects.count(), 0)
        self.assertFalse(AuditEvent.objects.filter(action="EQUIPMENT_REGISTERED").exists())
        self.assertEqual(AssetCodeSequence.objects.get(pk=1).last_value, sequence_before)


class TransitionServiceTests(InventoryServiceTestBase):
    def test_invalid_transitions_are_refused_without_writes(self):
        equipment = self.register()
        before_count = EquipmentStateTransition.objects.count()
        error = self.assert_api_error(
            "INVALID_STATE_TRANSITION", 409, services.transition_equipment,
            self.admin, equipment.id, STATE_BORROWED, "PICKUP")
        self.assertEqual(error.api_details[0]["meta"]["current_state"], STATE_AVAILABLE)
        self.assertEqual(error.api_details[0]["meta"]["target_state"], STATE_BORROWED)
        self.assert_api_error(
            "INVALID_STATE_TRANSITION", 409, services.transition_equipment,
            self.admin, equipment.id, "NOT_A_STATE", "ARCHIVAL", reason="x")
        self.assert_api_error(
            "VALIDATION_ERROR", 400, services.transition_equipment,
            self.admin, equipment.id, STATE_ARCHIVED, "ARCHIVAL", reason="   ")
        self.assert_api_error(
            "VALIDATION_ERROR", 400, services.transition_equipment,
            None, equipment.id, STATE_ARCHIVED, "ARCHIVAL", reason="Retired")
        self.assert_api_error(
            "VALIDATION_ERROR", 400, services.transition_equipment,
            self.admin, equipment.id, STATE_AVAILABLE, "NOT_A_SOURCE")
        self.assert_api_error(
            "NOT_FOUND", 404, services.transition_equipment,
            self.admin, 999999, STATE_ARCHIVED, "ARCHIVAL", reason="Retired")
        equipment.refresh_from_db()
        self.assertEqual(equipment.state, STATE_AVAILABLE)
        self.assertEqual(EquipmentStateTransition.objects.count(), before_count)

    def test_valid_transition_chain_and_system_expiry(self):
        equipment = self.register()
        services.transition_equipment(
            self.admin, equipment.id, STATE_RESERVED, "REQUEST_APPROVAL")
        equipment.refresh_from_db()
        self.assertEqual(equipment.state, STATE_RESERVED)
        services.transition_equipment(
            None, equipment.id, STATE_AVAILABLE, "RESERVATION_EXPIRY")
        equipment.refresh_from_db()
        self.assertEqual(equipment.state, STATE_AVAILABLE)
        transitions = list(
            EquipmentStateTransition.objects.filter(equipment=equipment).order_by("id"))
        self.assertEqual([t.to_state for t in transitions],
                         [STATE_AVAILABLE, STATE_RESERVED, STATE_AVAILABLE])
        expiry = transitions[-1]
        self.assertIsNone(expiry.actor_id)
        self.assertEqual(expiry.source_type, "RESERVATION_EXPIRY")
        self.assertEqual(expiry.from_state, STATE_RESERVED)

    def test_borrowed_and_damaged_paths_require_approved_sources(self):
        equipment = self.register()
        services.transition_equipment(
            self.admin, equipment.id, STATE_RESERVED, "REQUEST_APPROVAL")
        services.transition_equipment(
            self.staff, equipment.id, STATE_BORROWED, "PICKUP")
        equipment.refresh_from_db()
        self.assertEqual(equipment.state, STATE_BORROWED)
        # Borrowed items can only return via RETURN, be declared lost, or go to maintenance.
        self.assert_api_error(
            "INVALID_STATE_TRANSITION", 409, services.transition_equipment,
            self.admin, equipment.id, STATE_AVAILABLE, "ADMIN_CORRECTION", reason="Shortcut")
        services.transition_equipment(
            self.admin, equipment.id, STATE_UNDER_MAINTENANCE, "RETURN",
            reason="Screen cracked")
        equipment.refresh_from_db()
        self.assertEqual(equipment.state, STATE_UNDER_MAINTENANCE)
        # Maintenance resolution requires a reason.
        self.assert_api_error(
            "VALIDATION_ERROR", 400, services.transition_equipment,
            self.admin, equipment.id, STATE_DAMAGED, "MAINTENANCE_RESOLUTION")
        services.transition_equipment(
            self.admin, equipment.id, STATE_DAMAGED, "MAINTENANCE_RESOLUTION",
            reason="Not economical to repair", source_id=7)
        equipment.refresh_from_db()
        self.assertEqual(equipment.state, STATE_DAMAGED)
        transition = EquipmentStateTransition.objects.filter(
            equipment=equipment).order_by("-id").first()
        self.assertEqual(transition.source_id, 7)
        self.assertEqual(transition.reason, "Not economical to repair")
        # Damaged items can only be archived or explicitly corrected by an administrator.
        self.assert_api_error(
            "INVALID_STATE_TRANSITION", 409, services.transition_equipment,
            self.admin, equipment.id, STATE_AVAILABLE, "MAINTENANCE_RESOLUTION", reason="Fix")
        services.transition_equipment(
            self.admin, equipment.id, STATE_AVAILABLE, "ADMIN_CORRECTION",
            reason="Verified no fault")
        equipment.refresh_from_db()
        self.assertEqual(equipment.state, STATE_AVAILABLE)

    def test_admin_correction_is_limited_to_three_states(self):
        equipment = self.register()
        self.assert_api_error(
            "INVALID_STATE_TRANSITION", 409, services.transition_equipment,
            self.admin, equipment.id, STATE_LOST, "ADMIN_CORRECTION", reason="Correction")
        services.transition_equipment(
            self.admin, equipment.id, STATE_UNDER_MAINTENANCE, "ADMIN_CORRECTION",
            reason="Discovering a fault")
        equipment.refresh_from_db()
        self.assertEqual(equipment.state, STATE_UNDER_MAINTENANCE)

    def test_archived_is_terminal_for_generic_transitions(self):
        equipment = self.register()
        services.archive_equipment(self.admin, equipment.id, reason="End of life")
        for to_state in [STATE_AVAILABLE, STATE_UNDER_MAINTENANCE, STATE_DAMAGED, STATE_LOST]:
            with self.subTest(to_state=to_state):
                self.assert_api_error(
                    "INVALID_STATE_TRANSITION", 409, services.transition_equipment,
                    self.admin, equipment.id, to_state, "ADMIN_CORRECTION", reason="Unarchive?")


class DescriptiveEditAndArchiveServiceTests(InventoryServiceTestBase):
    def test_descriptive_edit_preserves_identity_state_and_history(self):
        equipment = self.register()
        other_category = services.create_category(self.admin, name="Tripods")
        identifiers_before = list(
            EquipmentIdentifier.objects.filter(equipment=equipment).order_by("id")
            .values_list("id", "identifier_type", "value", "status"))
        transitions_before = list(
            EquipmentStateTransition.objects.filter(equipment=equipment)
            .values_list("id", "from_state", "to_state", "source_type"))

        updated = services.update_equipment(
            self.admin, equipment.id, name="Canon EOS 700D (body only)",
            description="Updated description", category_id=other_category.id,
            notes="Minor cosmetic wear")
        self.assertEqual(updated.name, "Canon EOS 700D (body only)")
        self.assertEqual(updated.category_id, other_category.id)
        self.assertEqual(updated.notes, "Minor cosmetic wear")
        updated.refresh_from_db()
        self.assertEqual(updated.state, STATE_AVAILABLE)
        self.assertEqual(
            list(EquipmentIdentifier.objects.filter(equipment=equipment)
                 .order_by("id").values_list("id", "identifier_type", "value", "status")),
            identifiers_before,
        )
        self.assertEqual(
            list(EquipmentStateTransition.objects.filter(equipment=equipment)
                 .order_by("id").values_list("id", "from_state", "to_state", "source_type")),
            transitions_before,
        )
        event = AuditEvent.objects.get(action="EQUIPMENT_MODIFIED", target_id=equipment.id)
        self.assertEqual(event.before_values["name"], "Canon EOS 700D")
        self.assertEqual(event.after_values["name"], "Canon EOS 700D (body only)")
        self.assertEqual(event.before_values["category_id"], self.category.id)
        self.assertEqual(event.after_values["category_id"], other_category.id)
        self.assertEqual(event.before_values["state"], STATE_AVAILABLE)
        self.assertEqual(event.after_values["state"], STATE_AVAILABLE)
        self.assertEqual(event.before_values["asset_code"], event.after_values["asset_code"])

        # A no-op edit writes no audit event.
        services.update_equipment(self.admin, equipment.id, name=updated.name,
                                  description=updated.description,
                                  category_id=updated.category_id, notes=updated.notes)
        self.assertEqual(
            AuditEvent.objects.filter(action="EQUIPMENT_MODIFIED", target_id=equipment.id).count(), 1)

    def test_update_validations_and_permissions(self):
        equipment = self.register()
        self.assert_api_error(
            "VALIDATION_ERROR", 400, services.update_equipment, self.admin, equipment.id,
            name="   ")
        self.assert_api_error(
            "VALIDATION_ERROR", 400, services.update_equipment, self.admin, equipment.id,
            category_id=999999)
        self.assert_api_error(
            "NOT_FOUND", 404, services.update_equipment, self.admin, 999999, name="Missing")
        self.assert_api_error(
            "ADMIN_REQUIRED", 403, services.update_equipment, self.staff, equipment.id,
            name="Staff Edit")
        self.assert_api_error(
            "AUTHENTICATION_REQUIRED", 401, services.update_equipment, None, equipment.id,
            name="No Actor")

    def test_archive_available_item_sets_metadata_transition_and_audit(self):
        equipment = self.register()
        active_before = list(
            EquipmentIdentifier.objects.filter(equipment=equipment, status=IDENTIFIER_ACTIVE)
            .order_by("id").values_list("identifier_type", "value"))
        archived = services.archive_equipment(
            self.admin, equipment.id, reason="Beyond economical repair", request_id="req-arch")
        archived.refresh_from_db()
        self.assertEqual(archived.state, STATE_ARCHIVED)
        self.assertIsNotNone(archived.archived_at)
        self.assertEqual(archived.archived_by_id, self.admin.id)
        self.assertEqual(archived.archive_reason, "Beyond economical repair")
        self.assertGreaterEqual(archived.archived_at, archived.registered_at)
        # Identifiers remain active on an archived item, but it resolves ARCHIVED.
        self.assertEqual(
            list(EquipmentIdentifier.objects.filter(equipment=equipment, status="ACTIVE")
                 .order_by("id").values_list("identifier_type", "value")),
            active_before,
        )
        transition = EquipmentStateTransition.objects.filter(equipment=equipment).order_by("-id").first()
        self.assertEqual(transition.from_state, STATE_AVAILABLE)
        self.assertEqual(transition.to_state, STATE_ARCHIVED)
        self.assertEqual(transition.source_type, "ARCHIVAL")
        self.assertEqual(transition.reason, "Beyond economical repair")
        event = AuditEvent.objects.get(action="EQUIPMENT_ARCHIVED", target_id=equipment.id)
        self.assertEqual(event.before_values["state"], STATE_AVAILABLE)
        self.assertEqual(event.after_values["state"], STATE_ARCHIVED)
        self.assertEqual(event.reason, "Beyond economical repair")
        self.assertEqual(event.request_correlation_id, "req-arch")
        # Re-archiving is refused.
        self.assert_api_error(
            "ITEM_ARCHIVED", 409, services.archive_equipment, self.admin, equipment.id,
            reason="Again")
        # Archived items cannot have identifiers replaced.
        self.assert_api_error(
            "ITEM_ARCHIVED", 409, services.replace_identifiers, self.admin, equipment.id,
            reason="New label")

    def test_archive_requires_reason_and_refuses_active_custody_states(self):
        equipment = self.register()
        self.assert_api_error(
            "VALIDATION_ERROR", 400, services.archive_equipment, self.admin, equipment.id,
            reason="  ")
        self.assert_api_error(
            "ADMIN_REQUIRED", 403, services.archive_equipment, self.staff, equipment.id,
            reason="Retired")
        self.assert_api_error(
            "AUTHENTICATION_REQUIRED", 401, services.archive_equipment, None, equipment.id,
            reason="Retired")
        services.transition_equipment(
            self.admin, equipment.id, STATE_RESERVED, "REQUEST_APPROVAL")
        error = self.assert_api_error(
            "EQUIPMENT_NOT_AVAILABLE", 409, services.archive_equipment, self.admin,
            equipment.id, reason="Retired")
        self.assertEqual(error.api_details[0]["meta"]["current_state"], STATE_RESERVED)
        services.transition_equipment(
            self.admin, equipment.id, STATE_BORROWED, "PICKUP")
        self.assert_api_error(
            "EQUIPMENT_NOT_AVAILABLE", 409, services.archive_equipment, self.admin,
            equipment.id, reason="Retired")
        equipment.refresh_from_db()
        self.assertEqual(equipment.state, STATE_BORROWED)
        self.assertFalse(AuditEvent.objects.filter(action="EQUIPMENT_ARCHIVED").exists())

    def test_archive_from_damaged_and_lost_states_is_allowed(self):
        damaged = self.register(name="Damaged Item")
        services.transition_equipment(
            self.admin, damaged.id, STATE_UNDER_MAINTENANCE, "ADMIN_CORRECTION", reason="Fault")
        services.transition_equipment(
            self.admin, damaged.id, STATE_DAMAGED, "MAINTENANCE_RESOLUTION", reason="Broken")
        archived = services.archive_equipment(self.admin, damaged.id, reason="Disposed")
        self.assertEqual(archived.state, STATE_ARCHIVED)

        lost = self.register(name="Lost Item")
        services.transition_equipment(
            self.admin, lost.id, STATE_RESERVED, "REQUEST_APPROVAL")
        services.transition_equipment(
            self.admin, lost.id, STATE_BORROWED, "PICKUP")
        services.transition_equipment(
            self.admin, lost.id, STATE_LOST, "LOSS_DECLARATION", reason="Not returned")
        archived_lost = services.archive_equipment(self.admin, lost.id, reason="Written off")
        self.assertEqual(archived_lost.state, STATE_ARCHIVED)


class IdentifierReplacementServiceTests(InventoryServiceTestBase):
    def test_replacement_retires_old_issues_new_and_audits_lineage(self):
        equipment = self.register()
        old = self.active_identifiers(equipment)
        old_qr, old_asset = old[IDENTIFIER_QR], old[IDENTIFIER_ASSET_CODE]

        services.replace_identifiers(
            self.admin, equipment.id, reason="Water damage to label",
            expected_qr_value=old_qr.value, expected_asset_code=old_asset.value,
            request_id="req-replace")
        new = self.active_identifiers(equipment)
        new_qr, new_asset = new[IDENTIFIER_QR], new[IDENTIFIER_ASSET_CODE]
        self.assertNotEqual(new_qr.value, old_qr.value)
        self.assertNotEqual(new_asset.value, old_asset.value)
        self.assertEqual(new_asset.value, "ITEM-0002")
        self.assertEqual(new_qr.replaces_identifier_id, old_qr.id)
        self.assertEqual(new_asset.replaces_identifier_id, old_asset.id)

        for retired in (old_qr, old_asset):
            retired.refresh_from_db()
            self.assertEqual(retired.status, IDENTIFIER_RETIRED)
            self.assertIsNotNone(retired.retired_at)
            self.assertEqual(retired.retired_by_id, self.admin.id)
            self.assertEqual(retired.retirement_reason, "Water damage to label")
        # Retired values are preserved, not deleted or reused.
        self.assertEqual(EquipmentIdentifier.objects.filter(equipment=equipment).count(), 4)
        self.assertTrue(EquipmentIdentifier.objects.filter(value=old_qr.value).exists())
        self.assertFalse(EquipmentIdentifier.objects.filter(
            value=old_qr.value, status=IDENTIFIER_ACTIVE).exists())

        # Old QR and old asset code resolve UNKNOWN; new ones resolve VALID.
        old_qr_result = services.resolve_code(codec.format_qr_payload(old_qr.value), "QR")
        self.assertEqual(old_qr_result["classification"], "UNKNOWN")
        self.assertIsNone(old_qr_result["equipment"])
        old_asset_result = services.resolve_code(old_asset.value, "ASSET_CODE")
        self.assertEqual(old_asset_result["classification"], "UNKNOWN")
        self.assertEqual(
            services.resolve_code(codec.format_qr_payload(new_qr.value), "QR")["classification"],
            "VALID",
        )
        self.assertEqual(services.resolve_code(new_asset.value)["classification"], "VALID")

        event = AuditEvent.objects.get(action="IDENTIFIER_REPLACED", target_id=equipment.id)
        self.assertEqual(event.before_values["active_qr_value"], old_qr.value)
        self.assertEqual(event.before_values["asset_code"], old_asset.value)
        self.assertEqual(event.after_values["active_qr_value"], new_qr.value)
        self.assertEqual(event.after_values["asset_code"], new_asset.value)
        self.assertEqual(event.reason, "Water damage to label")
        self.assertEqual(event.request_correlation_id, "req-replace")

    def test_replacement_validation_permissions_and_stale_conflict(self):
        equipment = self.register()
        old = self.active_identifiers(equipment)
        self.assert_api_error(
            "VALIDATION_ERROR", 400, services.replace_identifiers, self.admin, equipment.id,
            reason="")
        self.assert_api_error(
            "ADMIN_REQUIRED", 403, services.replace_identifiers, self.staff, equipment.id,
            reason="Label damaged")
        self.assert_api_error(
            "AUTHENTICATION_REQUIRED", 401, services.replace_identifiers, None, equipment.id,
            reason="Label damaged")
        self.assert_api_error(
            "NOT_FOUND", 404, services.replace_identifiers, self.admin, 999999,
            reason="Label damaged")
        error = self.assert_api_error(
            "CONCURRENT_MODIFICATION", 409, services.replace_identifiers, self.admin,
            equipment.id, reason="Label damaged",
            expected_qr_value="F" * 32, expected_asset_code=old[IDENTIFIER_ASSET_CODE].value)
        self.assertEqual(error.api_details[0]["code"], "STALE_IDENTIFIER")
        self.assertEqual(
            self.active_identifiers(equipment)[IDENTIFIER_QR].value,
            old[IDENTIFIER_QR].value,
        )
        self.assertEqual(EquipmentIdentifier.objects.filter(equipment=equipment).count(), 2)
        self.assertFalse(AuditEvent.objects.filter(action="IDENTIFIER_REPLACED").exists())

    def test_replacement_rolls_back_retirements_new_identifiers_and_audit_on_failure(self):
        equipment = self.register()
        old = self.active_identifiers(equipment)
        sequence_before = AssetCodeSequence.objects.get(pk=1).last_value
        with mock.patch(
            "apps.inventory.services.create_event", side_effect=RuntimeError("audit down")
        ):
            with self.assertRaises(RuntimeError):
                services.replace_identifiers(self.admin, equipment.id, reason="Label damaged")
        active = self.active_identifiers(equipment)
        self.assertEqual(active[IDENTIFIER_QR].value, old[IDENTIFIER_QR].value)
        self.assertEqual(active[IDENTIFIER_ASSET_CODE].value, old[IDENTIFIER_ASSET_CODE].value)
        self.assertEqual(EquipmentIdentifier.objects.filter(equipment=equipment).count(), 2)
        self.assertFalse(
            EquipmentIdentifier.objects.filter(equipment=equipment, status=IDENTIFIER_RETIRED)
            .exists())
        self.assertEqual(AssetCodeSequence.objects.get(pk=1).last_value, sequence_before)
        self.assertFalse(AuditEvent.objects.filter(action="IDENTIFIER_REPLACED").exists())

    def test_repeated_replacement_keeps_monotonic_asset_codes_and_never_reuses_values(self):
        equipment = self.register()
        seen_qr = set()
        seen_asset = set()
        for index in range(3):
            active = self.active_identifiers(equipment)
            seen_qr.add(active[IDENTIFIER_QR].value)
            seen_asset.add(active[IDENTIFIER_ASSET_CODE].value)
            services.replace_identifiers(self.admin, equipment.id, reason=f"Replacement {index}")
        final_active = self.active_identifiers(equipment)
        seen_qr.add(final_active[IDENTIFIER_QR].value)
        seen_asset.add(final_active[IDENTIFIER_ASSET_CODE].value)
        self.assertEqual(seen_qr, set(
            EquipmentIdentifier.objects.filter(
                equipment=equipment, identifier_type=IDENTIFIER_QR)
            .values_list("value", flat=True)))
        self.assertEqual(seen_asset, {"ITEM-0001", "ITEM-0002", "ITEM-0003", "ITEM-0004"})
        self.assertEqual(EquipmentIdentifier.objects.filter(equipment=equipment).count(), 8)


class ResolutionServiceTests(InventoryServiceTestBase):
    def _equipment_in_state(self, state, name="Camera"):
        equipment = self.register(name=name)
        if state == STATE_AVAILABLE:
            return equipment
        if state == STATE_RESERVED:
            services.transition_equipment(
                self.admin, equipment.id, STATE_RESERVED, "REQUEST_APPROVAL")
        elif state == STATE_BORROWED:
            services.transition_equipment(
                self.admin, equipment.id, STATE_RESERVED, "REQUEST_APPROVAL")
            services.transition_equipment(self.admin, equipment.id, STATE_BORROWED, "PICKUP")
        elif state == STATE_UNDER_MAINTENANCE:
            services.transition_equipment(
                self.admin, equipment.id, STATE_UNDER_MAINTENANCE, "ADMIN_CORRECTION",
                reason="Sent to maintenance")
        elif state == STATE_DAMAGED:
            services.transition_equipment(
                self.admin, equipment.id, STATE_UNDER_MAINTENANCE, "ADMIN_CORRECTION",
                reason="Fault")
            services.transition_equipment(
                self.admin, equipment.id, STATE_DAMAGED, "MAINTENANCE_RESOLUTION",
                reason="Damaged")
        elif state == STATE_LOST:
            services.transition_equipment(
                self.admin, equipment.id, STATE_RESERVED, "REQUEST_APPROVAL")
            services.transition_equipment(self.admin, equipment.id, STATE_BORROWED, "PICKUP")
            services.transition_equipment(
                self.admin, equipment.id, STATE_LOST, "LOSS_DECLARATION", reason="Lost")
        elif state == STATE_ARCHIVED:
            services.archive_equipment(self.admin, equipment.id, reason="Retired")
        equipment.refresh_from_db()
        return equipment

    def test_valid_qr_and_asset_code_resolve_to_same_available_record(self):
        equipment = self.register()
        active = self.active_identifiers(equipment)
        payload = codec.format_qr_payload(active[IDENTIFIER_QR].value)
        qr_result = services.resolve_code(payload, "QR")
        asset_result = services.resolve_code(f"  {active[IDENTIFIER_ASSET_CODE].value.lower()}  ")
        auto_qr = services.resolve_code(payload)
        for result, expected_type in [
            (qr_result, IDENTIFIER_QR),
            (asset_result, IDENTIFIER_ASSET_CODE),
            (auto_qr, IDENTIFIER_QR),
        ]:
            self.assertEqual(result["classification"], "VALID")
            self.assertEqual(result["code_type"], expected_type)
            self.assertEqual(result["equipment"].id, equipment.id)
            self.assertEqual(result["state"], STATE_AVAILABLE)
            self.assertEqual(result["message"], "Registered item is available for a new request.")

    def test_state_classifications(self):
        expected = {
            STATE_RESERVED: "UNAVAILABLE",
            STATE_UNDER_MAINTENANCE: "UNAVAILABLE",
            STATE_DAMAGED: "UNAVAILABLE",
            STATE_LOST: "UNAVAILABLE",
            STATE_BORROWED: "ALREADY_BORROWED",
            STATE_ARCHIVED: "ARCHIVED",
        }
        for state, classification in expected.items():
            with self.subTest(state=state):
                equipment = self._equipment_in_state(state, name=f"Item {state}")
                active = self.active_identifiers(equipment)
                qr_result = services.resolve_code(
                    codec.format_qr_payload(active[IDENTIFIER_QR].value), "QR")
                asset_result = services.resolve_code(active[IDENTIFIER_ASSET_CODE].value)
                for result in (qr_result, asset_result):
                    self.assertEqual(result["classification"], classification)
                    self.assertEqual(result["equipment"].id, equipment.id)
                    self.assertEqual(result["state"], state)
                if classification == "ARCHIVED":
                    self.assertEqual(
                        qr_result["message"], "This item is archived and cannot be borrowed.")
                if classification == "ALREADY_BORROWED":
                    self.assertEqual(qr_result["message"], "This item is currently borrowed.")

    def test_unknown_and_malformed_classifications(self):
        active = self.active_identifiers(self.register())
        qr = active[IDENTIFIER_QR].value
        cases = [
            (f"BORROW:ITEM:{'0' * 32}", "QR", "UNKNOWN", "QR"),
            (f"BORROW:ITEM:{'0' * 32}", "AUTO", "UNKNOWN", "QR"),
            ("ITEM-9999", "ASSET_CODE", "UNKNOWN", "ASSET_CODE"),
            ("item-9999", "AUTO", "UNKNOWN", "ASSET_CODE"),
            (f"BORROW:ITEM:{qr.lower()}", "QR", "MALFORMED", "QR"),
            (f"BORROW:ITEM:{qr.lower()}", "AUTO", "MALFORMED", "QR"),
            (f" BORROW:ITEM:{qr} ", "QR", "MALFORMED", "QR"),
            ("ITEM-12", "ASSET_CODE", "MALFORMED", "ASSET_CODE"),
            ("ITEM-12", "AUTO", "MALFORMED", "ASSET_CODE"),
            ("junk", "AUTO", "MALFORMED", "UNKNOWN"),
            (f"BORROW:ITEM:{qr}", "ASSET_CODE", "MALFORMED", "ASSET_CODE"),
            ("ITEM-0001", "QR", "MALFORMED", "QR"),
        ]
        for raw, code_type, classification, resolved_type in cases:
            with self.subTest(raw=raw, code_type=code_type):
                result = services.resolve_code(raw, code_type)
                self.assertEqual(result["classification"], classification)
                self.assertEqual(result["code_type"], resolved_type)
                self.assertIsNone(result["equipment"])
                self.assertIsNone(result["state"])

    def test_resolve_does_not_mutate_state_or_write_audit(self):
        equipment = self.register()
        active = self.active_identifiers(equipment)
        transition_count = EquipmentStateTransition.objects.count()
        audit_count = AuditEvent.objects.count()
        services.resolve_code(codec.format_qr_payload(active[IDENTIFIER_QR].value))
        services.resolve_code(active[IDENTIFIER_ASSET_CODE].value)
        services.resolve_code("junk")
        equipment.refresh_from_db()
        self.assertEqual(equipment.state, STATE_AVAILABLE)
        self.assertEqual(EquipmentStateTransition.objects.count(), transition_count)
        self.assertEqual(AuditEvent.objects.count(), audit_count)

    def test_resolve_validates_input_shape(self):
        for raw in ["", "   ", "x" * 129, None, 123]:
            with self.subTest(raw=raw):
                self.assert_api_error(
                    "VALIDATION_ERROR", 400, services.resolve_code, raw)
        self.assert_api_error(
            "VALIDATION_ERROR", 400, services.resolve_code, "ITEM-0001", "UNKNOWN_TYPE")
