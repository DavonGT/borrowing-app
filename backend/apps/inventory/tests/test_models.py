from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from apps.accounts.constants import ROLE_ADMIN
from apps.accounts.models import Account
from apps.inventory.constants import (
    IDENTIFIER_ACTIVE,
    IDENTIFIER_ASSET_CODE,
    IDENTIFIER_QR,
    IDENTIFIER_RETIRED,
    STATE_ARCHIVED,
    STATE_AVAILABLE,
    STATE_BORROWED,
)
from apps.inventory.models import (
    AssetCodeSequence,
    Category,
    Equipment,
    EquipmentIdentifier,
    EquipmentStateTransition,
)

PASSWORD = "valid-password-123"


class InventoryModelTestBase(TestCase):
    def setUp(self):
        self.admin = Account.objects.create_superuser(
            username="admin", full_name="Admin One", password=PASSWORD)
        self.category = Category.objects.create(name="Cameras")

    def make_equipment(self, **overrides):
        now = timezone.now()
        values = {
            "name": "Camera",
            "category": self.category,
            "item_kind": "SERIALIZED",
            "state": STATE_AVAILABLE,
            "initial_condition_code": "GOOD",
            "registered_by": self.admin,
            "registered_at": now,
            "created_at": now,
        }
        values.update(overrides)
        return Equipment.objects.create(**values)

    def make_identifier(self, equipment, identifier_type, value, **overrides):
        now = timezone.now()
        values = {
            "equipment": equipment,
            "identifier_type": identifier_type,
            "value": value,
            "status": IDENTIFIER_ACTIVE,
            "issued_at": now,
            "issued_by": self.admin,
        }
        values.update(overrides)
        return EquipmentIdentifier.objects.create(**values)


class CategoryAndSequenceModelTests(InventoryModelTestBase):
    def test_category_name_is_case_insensitively_unique(self):
        Category.objects.create(name="Tripods", description="Supports")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Category.objects.create(name="tripods")

    def test_asset_code_sequence_is_seeded_once(self):
        sequence = AssetCodeSequence.objects.get(pk=1)
        self.assertEqual(sequence.last_value, 0)
        self.assertEqual(AssetCodeSequence.objects.count(), 1)


class EquipmentModelConstraintTests(InventoryModelTestBase):
    def test_equipment_rejects_invalid_kind_state_and_condition(self):
        invalid_sets = [
            {"item_kind": "BULK_LOT", "state": STATE_AVAILABLE, "initial_condition_code": "GOOD"},
            {"item_kind": "SERIALIZED", "state": "MISSING", "initial_condition_code": "GOOD"},
            {"item_kind": "SERIALIZED", "state": STATE_AVAILABLE, "initial_condition_code": "BROKEN"},
        ]
        for overrides in invalid_sets:
            with self.subTest(overrides=overrides):
                with self.assertRaises(IntegrityError):
                    with transaction.atomic():
                        self.make_equipment(**overrides)

    def test_non_good_condition_requires_notes_at_database_level(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.make_equipment(
                    state="UNDER_MAINTENANCE", initial_condition_code="DAMAGED", notes=None)
        equipment = self.make_equipment(
            state="UNDER_MAINTENANCE", initial_condition_code="DAMAGED",
            notes="Lens cracked on intake")
        self.assertEqual(equipment.initial_condition_code, "DAMAGED")

    def test_archive_consistency_constraints(self):
        now = timezone.now()
        # Archived state and archived_at must agree.
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.make_equipment(state=STATE_ARCHIVED, archived_at=None)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.make_equipment(
                    state=STATE_AVAILABLE, archived_at=now, registered_at=now,
                    archived_by=self.admin, archive_reason="Retired")
        # Archive metadata must be complete.
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.make_equipment(
                    state=STATE_ARCHIVED, archived_at=now, registered_at=now,
                    archived_by=None, archive_reason="Retired")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.make_equipment(
                    state=STATE_ARCHIVED, archived_at=now, registered_at=now,
                    archived_by=self.admin, archive_reason=None)
        # archived_at cannot precede registration.
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.make_equipment(
                    state=STATE_ARCHIVED, archived_at=now - timedelta(minutes=1),
                    registered_at=now, archived_by=self.admin, archive_reason="Retired")
        archived = self.make_equipment(
            state=STATE_ARCHIVED, archived_at=now, registered_at=now,
            archived_by=self.admin, archive_reason="Retired")
        self.assertEqual(archived.state, STATE_ARCHIVED)

    def test_equipment_save_guard_blocks_direct_state_archive_and_registration_edits(self):
        equipment = self.make_equipment()
        equipment.name = "Renamed"
        equipment.save()
        equipment.refresh_from_db()
        self.assertEqual(equipment.name, "Renamed")

        equipment.state = STATE_BORROWED
        with self.assertRaises(ValidationError):
            equipment.save()
        equipment.refresh_from_db()
        self.assertEqual(equipment.state, STATE_AVAILABLE)

        equipment.archived_at = timezone.now()
        equipment.archived_by = self.admin
        equipment.archive_reason = "Direct edit"
        with self.assertRaises(ValidationError):
            equipment.save()

        equipment.refresh_from_db()
        equipment.initial_condition_code = "DAMAGED"
        equipment.notes = "Changed"
        with self.assertRaises(ValidationError):
            equipment.save()

        with self.assertRaises(PermissionError):
            equipment.delete()
        self.assertTrue(Equipment.objects.filter(pk=equipment.pk).exists())

    def test_category_in_use_cannot_be_deleted(self):
        self.make_equipment()
        from django.db.models.deletion import RestrictedError

        with self.assertRaises(RestrictedError):
            with transaction.atomic():
                self.category.delete()
        self.assertTrue(Category.objects.filter(pk=self.category.pk).exists())


class IdentifierModelTests(InventoryModelTestBase):
    QR = "A" * 32

    def setUp(self):
        super().setUp()
        self.equipment = self.make_equipment()

    def test_qr_and_asset_code_formats_are_enforced(self):
        for bad in ["a" * 32, "A" * 31, "A" * 31 + "-", "G" * 32]:
            with self.subTest(qr=bad):
                with self.assertRaises(IntegrityError):
                    with transaction.atomic():
                        self.make_identifier(self.equipment, IDENTIFIER_QR, bad)
        for bad in ["ITEM-001", "item-0001", "ITEM-AB12", "ITEM-0001 "]:
            with self.subTest(asset=bad):
                with self.assertRaises(IntegrityError):
                    with transaction.atomic():
                        self.make_identifier(self.equipment, IDENTIFIER_ASSET_CODE, bad)
        identifier = self.make_identifier(self.equipment, IDENTIFIER_QR, self.QR)
        self.assertEqual(identifier.value, self.QR)

    def test_identifier_values_are_globally_unique_including_retired(self):
        now = timezone.now()
        first = self.make_identifier(self.equipment, IDENTIFIER_QR, self.QR, issued_at=now)
        first.status = IDENTIFIER_RETIRED
        first.retired_at = now
        first.retired_by = self.admin
        first.retirement_reason = "Damaged label"
        first.save()
        other = self.make_equipment(name="Other Camera")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.make_identifier(other, IDENTIFIER_QR, self.QR)

    def test_one_active_identifier_per_equipment_and_type(self):
        self.make_identifier(self.equipment, IDENTIFIER_QR, self.QR)
        self.make_identifier(self.equipment, IDENTIFIER_ASSET_CODE, "ITEM-0001")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.make_identifier(self.equipment, IDENTIFIER_QR, "B" * 32)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.make_identifier(self.equipment, IDENTIFIER_ASSET_CODE, "ITEM-0002")

    def test_retired_identifier_constraints_and_single_replacement_link(self):
        now = timezone.now()
        old = self.make_identifier(self.equipment, IDENTIFIER_QR, self.QR, issued_at=now)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.make_identifier(
                    self.equipment, IDENTIFIER_QR, "B" * 32,
                    status=IDENTIFIER_RETIRED, retired_at=None,
                    retired_by=self.admin, retirement_reason="Bad")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.make_identifier(
                    self.equipment, IDENTIFIER_QR, "B" * 32,
                    status=IDENTIFIER_RETIRED, retired_at=now,
                    retired_by=None, retirement_reason="Bad")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.make_identifier(
                    self.equipment, IDENTIFIER_QR, "B" * 32,
                    status=IDENTIFIER_RETIRED, retired_at=now,
                    retired_by=self.admin, retirement_reason=None)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.make_identifier(
                    self.equipment, IDENTIFIER_QR, "B" * 32,
                    status=IDENTIFIER_RETIRED, retired_at=now - timedelta(minutes=1),
                    retired_by=self.admin, retirement_reason="Bad")
        # Retire the old row correctly.
        old.status = IDENTIFIER_RETIRED
        old.retired_at = now
        old.retired_by = self.admin
        old.retirement_reason = "Damaged label"
        old.save()
        replacement = self.make_identifier(
            self.equipment, IDENTIFIER_QR, "C" * 32, issued_at=now,
            replaces_identifier=old)
        # A retired identifier can only be replaced once.
        replacement.status = IDENTIFIER_RETIRED
        replacement.retired_at = now
        replacement.retired_by = self.admin
        replacement.retirement_reason = "Second damage"
        replacement.save()
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.make_identifier(
                    self.equipment, IDENTIFIER_QR, "D" * 32, replaces_identifier=old)
        # Self-replacement is refused.
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                EquipmentIdentifier.objects.filter(pk=replacement.pk).update(
                    replaces_identifier_id=replacement.pk)

    def test_identifier_identity_fields_and_history_are_immutable(self):
        identifier = self.make_identifier(self.equipment, IDENTIFIER_QR, self.QR)
        identifier.value = "B" * 32
        with self.assertRaises(ValidationError):
            identifier.save()
        identifier.refresh_from_db()
        identifier.identifier_type = IDENTIFIER_ASSET_CODE
        with self.assertRaises(ValidationError):
            identifier.save()
        identifier.refresh_from_db()
        other = self.make_equipment(name="Other")
        identifier.equipment = other
        with self.assertRaises(ValidationError):
            identifier.save()
        identifier.refresh_from_db()
        with self.assertRaises(PermissionError):
            identifier.delete()

        now = timezone.now()
        identifier.status = IDENTIFIER_RETIRED
        identifier.retired_at = now
        identifier.retired_by = self.admin
        identifier.retirement_reason = "Label replaced"
        identifier.save()
        identifier.retirement_reason = "Edited history"
        with self.assertRaises(ValidationError):
            identifier.save()


class TransitionModelTests(InventoryModelTestBase):
    def setUp(self):
        super().setUp()
        self.equipment = self.make_equipment()

    def test_transition_constraints(self):
        now = timezone.now()
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                EquipmentStateTransition.objects.create(
                    equipment=self.equipment, from_state=STATE_AVAILABLE,
                    to_state=STATE_AVAILABLE, actor=self.admin, occurred_at=now,
                    source_type="ARCHIVAL")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                EquipmentStateTransition.objects.create(
                    equipment=self.equipment, from_state=STATE_AVAILABLE,
                    to_state=STATE_ARCHIVED, actor=self.admin, occurred_at=now,
                    source_type="UNKNOWN_SOURCE")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                EquipmentStateTransition.objects.create(
                    equipment=self.equipment, from_state=STATE_AVAILABLE,
                    to_state=STATE_ARCHIVED, actor=None, occurred_at=now,
                    source_type="ARCHIVAL")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                EquipmentStateTransition.objects.create(
                    equipment=self.equipment, from_state=STATE_AVAILABLE,
                    to_state=STATE_ARCHIVED, actor=self.admin, occurred_at=now,
                    source_type="REGISTRATION")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                EquipmentStateTransition.objects.create(
                    equipment=self.equipment, from_state=None,
                    to_state=STATE_AVAILABLE, actor=self.admin, occurred_at=now,
                    source_type="ADMIN_CORRECTION")
        # System expiry transition without an actor is valid.
        transition = EquipmentStateTransition.objects.create(
            equipment=self.equipment, from_state="RESERVED", to_state=STATE_AVAILABLE,
            actor=None, occurred_at=now, source_type="RESERVATION_EXPIRY")
        self.assertIsNone(transition.actor_id)

    def test_transition_history_is_append_only(self):
        transition = EquipmentStateTransition.objects.create(
            equipment=self.equipment, from_state=None, to_state=STATE_AVAILABLE,
            actor=self.admin, occurred_at=timezone.now(), source_type="REGISTRATION")
        transition.to_state = STATE_ARCHIVED
        with self.assertRaises(ValidationError):
            transition.save()
        with self.assertRaises(PermissionError):
            transition.delete()
        with self.assertRaises(PermissionError):
            EquipmentStateTransition.objects.filter(pk=transition.pk).update(
                to_state=STATE_ARCHIVED)
        with self.assertRaises(PermissionError):
            EquipmentStateTransition.objects.filter(pk=transition.pk).delete()
        self.assertEqual(EquipmentStateTransition.objects.count(), 1)
