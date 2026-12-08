from django.conf import settings
from django.core.management.base import BaseCommand

from accounts.audit import prune_old_events


class Command(BaseCommand):
    help = "Prune user audit, login attempt, SMS, and expired OTP logs older than N days (default 30)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--days",
            type=int,
            default=int(getattr(settings, "AUDIT_RETENTION_DAYS", 30) or 30),
            help="Retention window in days (default: AUDIT_RETENTION_DAYS = 30).",
        )

    def handle(self, *args, **options):
        days = max(1, int(options["days"]))
        deleted = prune_old_events(retention_days=days)
        self.stdout.write(self.style.SUCCESS(f"Pruned {deleted} log record(s) older than {days} days."))
