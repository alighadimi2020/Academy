from .models import ConsultationRequest
from .study_models import StudyReport


def assigned_consultant_id(student_id):
    return ConsultationRequest.objects.filter(
        student_id=student_id, status=ConsultationRequest.Status.APPROVED,
        assigned_consultant__user__is_active=True,
    ).values_list("assigned_consultant__user_id", flat=True).first()


def publish_report(timer, consultant_id):
    # The timer identifies the lesson, even for two boxes with the same title.
    return StudyReport.objects.update_or_create(
        timer=timer,
        defaults={
            "student_id": timer.student_id,
            "consultant_id": consultant_id,
            "study_date": timer.study_date,
            "subject": timer.subject or (timer.plan.subject if timer.plan_id else "مطالعه"),
            "topic": timer.topic,
            "minutes": (timer.elapsed_seconds + 30) // 60,
            "test_count": timer.test_count,
            "notes": timer.notes,
            "manual_edits": timer.manual_edits,
        },
    )[0]


def recover_missing_reports(*, student_id=None, consultant_id=None):
    """Repair completed timers that have no report, without resending notifications."""
    from django.db import transaction
    from django.db.models import Q
    from .study_models import StudyTimer

    assignments = ConsultationRequest.objects.filter(
        status=ConsultationRequest.Status.APPROVED, assigned_consultant__user__is_active=True,
    )
    if consultant_id is not None:
        assignments = assignments.filter(assigned_consultant__user_id=consultant_id)
    if student_id is not None:
        assignments = assignments.filter(student_id=student_id)
    missing = StudyTimer.objects.filter(
        Q(finished_at__isnull=False) | Q(delivered_at__isnull=False),
        Q(elapsed_seconds__gt=0) | Q(test_count__gt=0) | ~Q(notes=""),
        is_deleted=False, running_since=None, study_report__isnull=True,
        student_id__in=assignments.values("student_id"),
    )
    count = 0
    for pk in missing.values_list("pk", flat=True).iterator():
        with transaction.atomic():
            timer = missing.select_for_update(of=("self",)).filter(pk=pk).first()
            if not timer or StudyReport.objects.filter(timer_id=pk).exists():
                continue
            recipient = assigned_consultant_id(timer.student_id)
            if not recipient or (consultant_id and recipient != consultant_id):
                continue
            if timer.plan_id and timer.plan.consultant_id != recipient:
                continue
            publish_report(timer, recipient)
            count += 1
    return count
