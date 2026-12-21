from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from apps.audit.constants import AUDIT_ACTIONS, AUDIT_RESULTS, HUMAN_ROLES, SYSTEM_ACTIONS


class AuditEventQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise PermissionError("Audit events are append-only.")

    def delete(self):
        raise PermissionError("Audit events are append-only.")


class AuditEventManager(models.Manager.from_queryset(AuditEventQuerySet)):
    pass


class AuditEvent(models.Model):
    occurred_at = models.DateTimeField(default=timezone.now)
    actor = models.ForeignKey(
        "accounts.Account", on_delete=models.RESTRICT, null=True, blank=True,
        related_name="audit_events")
    actor_role_snapshot = models.CharField(max_length=20, null=True, blank=True)
    action = models.CharField(max_length=50)
    target_type = models.CharField(max_length=40)
    target_id = models.BigIntegerField(null=True, blank=True)
    result = models.CharField(max_length=20)
    before_values = models.JSONField(null=True, blank=True)
    after_values = models.JSONField(null=True, blank=True)
    reason = models.TextField(null=True, blank=True)
    request_correlation_id = models.CharField(max_length=64, null=True, blank=True)

    objects = AuditEventManager()

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(action__in=AUDIT_ACTIONS), name="audit_action_valid"),
            models.CheckConstraint(
                condition=models.Q(result__in=AUDIT_RESULTS), name="audit_result_valid"),
            models.CheckConstraint(
                condition=(
                    models.Q(actor__isnull=False, actor_role_snapshot__in=HUMAN_ROLES)
                    | models.Q(actor__isnull=True, actor_role_snapshot__in=["SYSTEM", "UNKNOWN"])
                ),
                name="audit_actor_role_consistent",
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(actor_role_snapshot="UNKNOWN")
                    | models.Q(action="AUTHENTICATION_FAILED")
                ),
                name="audit_unknown_only_auth_failure",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(actor__isnull=False)
                    | ~models.Q(result="SUCCESS")
                    | models.Q(action__in=SYSTEM_ACTIONS)
                ),
                name="audit_system_success_actions",
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(actor_role_snapshot="SYSTEM")
                    | (models.Q(actor__isnull=True) & models.Q(action__in=SYSTEM_ACTIONS))
                ),
                name="audit_system_role_limited",
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(actor_role_snapshot="UNKNOWN")
                    | (models.Q(actor__isnull=True) & models.Q(action="AUTHENTICATION_FAILED"))
                ),
                name="audit_unknown_role_anonymous_failure",
            ),
        ]
        indexes = [
            models.Index(fields=["-occurred_at"], name="audit_occurred_idx"),
            models.Index(fields=["target_type", "target_id", "-occurred_at"],
                         name="audit_target_idx"),
            models.Index(fields=["actor", "-occurred_at"], name="audit_actor_idx"),
            models.Index(fields=["action", "-occurred_at"], name="audit_action_idx"),
            models.Index(fields=["result"], name="audit_result_idx"),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("Audit events are append-only and cannot be updated.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionError("Audit events are append-only.")

    def __str__(self):
        return f"{self.action} {self.target_type}:{self.target_id} ({self.result})"
