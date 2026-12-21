"""Persistent idempotency records (DATA_MODEL.md §3.16, API_SPECIFICATION.md §10)."""
from django.db import models
from django.utils import timezone


class IdempotencyRecord(models.Model):
    idempotency_key = models.CharField(max_length=64)
    actor = models.ForeignKey(
        "accounts.Account", on_delete=models.RESTRICT, related_name="idempotency_records")
    operation = models.CharField(max_length=50)
    request_fingerprint = models.CharField(max_length=64)
    response_status = models.SmallIntegerField(null=True, blank=True)
    response_body = models.JSONField(null=True, blank=True)
    resource_type = models.CharField(max_length=40, null=True, blank=True)
    resource_id = models.BigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["actor", "idempotency_key"], name="idempotency_actor_key_unique"),
            models.CheckConstraint(
                condition=models.Q(expires_at__gt=models.F("created_at")),
                name="idempotency_expiry_after_created",
            ),
        ]
        indexes = [
            models.Index(fields=["expires_at"], name="idempotency_expiry_idx"),
            models.Index(fields=["resource_type", "resource_id"], name="idempotency_resource_idx"),
        ]
