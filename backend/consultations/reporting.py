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
