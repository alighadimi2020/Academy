from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from consultations.study_models import StudyReport, StudyTimer

TEHRAN = ZoneInfo("Asia/Tehran")


def deliver_pending_daily_reports():
    from consultations.reporting import assigned_consultant_id, publish_report
    now = timezone.now()
    today = timezone.localtime(now, TEHRAN).date()
    pending = StudyTimer.objects.filter(study_date__lt=today, delivered_at__isnull=True).select_related("plan", "student")
    sent = 0
    delivered_groups = set()
    for timer in pending.iterator():
        with transaction.atomic():
            timer = StudyTimer.objects.select_for_update().get(pk=timer.pk)
            if timer.delivered_at:
                continue
            if timer.running_since:
                midnight = timezone.make_aware(datetime.combine(timer.study_date + timedelta(days=1), time.min), TEHRAN)
                stop_at = min(now, midnight)
                timer.elapsed_seconds += max(0, int((stop_at - timer.running_since).total_seconds()))
                timer.running_since = None
            if not timer.is_deleted and (timer.elapsed_seconds or timer.test_count or timer.notes.strip()):
                consultant_id = assigned_consultant_id(timer.student_id)
                if not consultant_id:
                    timer.save(update_fields=("elapsed_seconds", "running_since", "updated_at"))
                    continue
                report = publish_report(timer, consultant_id)
                sent += 1
                delivered_groups.add((report.consultant, timer.student, timer.study_date))
            timer.delivered_at = now
            timer.save(update_fields=("elapsed_seconds", "running_since", "delivered_at", "updated_at"))

    # Send Telegram notification cards to connected consultants
    try:
        from consultations.telegram_service import send_student_daily_report_to_consultant
        for consultant, student, s_date in delivered_groups:
            student_reports = list(StudyReport.objects.filter(consultant=consultant, student=student, study_date=s_date).order_by("id"))
            if student_reports:
                send_student_daily_report_to_consultant(consultant, student, s_date, student_reports)
    except Exception as exc:
        import logging
        logging.getLogger(__name__).error(f"Error sending Telegram daily reports: {exc}")

    return sent



class Command(BaseCommand):
    help = "Send completed or paused daily study reports to consultants after Tehran midnight."

    def handle(self, *args, **options):
        from consultations.reporting import recover_missing_reports
        sent = deliver_pending_daily_reports()
        sent += recover_missing_reports()
        self.stdout.write(self.style.SUCCESS(f"Sent {sent} daily study report(s)."))
