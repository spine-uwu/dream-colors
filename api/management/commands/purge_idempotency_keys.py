from django.core.management.base import BaseCommand
from django.utils import timezone

from api.models import IdempotencyRecord


class Command(BaseCommand):
    help = (
        "Delete idempotency keys past their expiry. Safe to run at any time; "
        "schedule it daily."
    )

    def handle(self, *args, **options):
        deleted, _ = IdempotencyRecord.objects.filter(
            expires_at__lte=timezone.now()
        ).delete()

        self.stdout.write(f"Deleted {deleted} expired idempotency key(s).")