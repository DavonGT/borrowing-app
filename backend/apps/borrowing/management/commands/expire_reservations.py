"""Lapse uncollected reservations past their 48-hour deadline."""
from django.core.management.base import BaseCommand
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.borrowing import services


class Command(BaseCommand):
    help = "Expire uncollected borrowing reservations older than 48 hours."

    def add_arguments(self, parser):
        parser.add_argument("--now", help="Override current time (ISO 8601 UTC).")

    def handle(self, *args, **options):
        now = None
        if options.get("now"):
            now = parse_datetime(options["now"])
            if now is None:
                raise ValueError("--now must be a valid ISO 8601 timestamp.")
            if timezone.is_naive(now):
                now = timezone.make_aware(now, timezone.utc)
        result = services.expire_uncollected_reservations(now=now)
        self.stdout.write(
            f"Expired {result['expired_lines']} reservation line(s) "
            f"and {result['expired_requests']} request(s)."
        )
