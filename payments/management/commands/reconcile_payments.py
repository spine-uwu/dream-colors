from django.core.management.base import BaseCommand

from payments import rules, services


class Command(BaseCommand):
    help = (
        "Check unfinished payments and refunds with the gateway. Recovers "
        "payments whose callback never arrived. Safe to run repeatedly; "
        "schedule it every few minutes."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--older-than-minutes", type=int, default=10,
            help="Only check attempts started at least this long ago.",
        )
        parser.add_argument(
            "--max-age-days", type=int, default=7,
            help="Ignore attempts older than this.",
        )

    def handle(self, *args, **options):
        if not rules.payments_available():
            self.stdout.write("Online payments are not enabled; nothing to do.")
            return

        counts = services.reconcile(
            older_than_minutes=options["older_than_minutes"],
            max_age_days=options["max_age_days"],
        )

        self.stdout.write(
            f"Checked {counts['payments']} payment(s) "
            f"({counts['settled']} settled) and {counts['refunds']} refund(s)."
        )