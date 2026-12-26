from django.conf import settings
from django.db import models
from django.db.models import Q


class IdempotencyRecord(models.Model):
    """Remembers the outcome of a request that carried an Idempotency-Key.

    A client that is unsure whether a request arrived (a timeout, a dropped
    connection, a double click) can send it again with the same key and get
    the original result back instead of a second order, payment or refund.
    """

    class State(models.TextChoices):
        IN_PROGRESS = "IN_PROGRESS", "In progress"
        COMPLETED = "COMPLETED", "Completed"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
    )
    # Which operation the key belongs to ("checkout", "payment_refund", ...).
    scope = models.CharField(max_length=40)
    key = models.CharField(max_length=128)
    # Fingerprint of method, path and body: the same key must mean the same request.
    request_hash = models.CharField(max_length=64)
    state = models.CharField(
        max_length=12, choices=State.choices, default=State.IN_PROGRESS
    )
    # When the current attempt started; an attempt that never finished (the
    # process died) is taken over once it is older than the lock timeout.
    locked_at = models.DateTimeField()
    response_status = models.PositiveSmallIntegerField(null=True, blank=True)
    response_body = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(db_index=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "scope", "key"], name="idempotency_unique_key"
            ),
            models.CheckConstraint(
                condition=Q(state__in=["IN_PROGRESS", "COMPLETED"]),
                name="idempotency_valid_state",
            ),
            models.CheckConstraint(
                condition=Q(state="IN_PROGRESS") | Q(response_status__isnull=False),
                name="idempotency_completed_has_a_response",
            ),
        ]

    def __str__(self):
        return f"{self.scope}:{self.key} ({self.state})"
