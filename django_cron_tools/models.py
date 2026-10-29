import copy
import uuid

import django
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from . import cron

# CheckConstraint's `check` argument was renamed to `condition` in Django 5.1.
_CHECK_CONSTRAINT_CONDITION = "condition" if django.VERSION >= (5, 1) else "check"


class Job(models.Model):
    name = models.CharField(_("name"), max_length=200, blank=True)
    job_type = models.CharField(_("job type"), max_length=100)
    kwargs = models.JSONField(_("kwargs"), default=dict, blank=True)
    cron_expression = models.CharField(
        _("cron expression"), max_length=100, null=True, blank=True
    )
    run_at = models.DateTimeField(_("run at"), null=True, blank=True)
    enabled = models.BooleanField(_("enabled"), default=True)
    next_run_at = models.DateTimeField(
        _("next run at"), null=True, blank=True, editable=False
    )
    allow_overlap = models.BooleanField(_("allow overlap"), default=False)
    max_retries = models.PositiveSmallIntegerField(_("max retries"), default=0)
    retry_delay = models.PositiveIntegerField(
        _("retry delay"), default=60, help_text=_("Seconds.")
    )
    retry_count = models.PositiveSmallIntegerField(
        _("retry count"), default=0, editable=False
    )
    tag = models.CharField(_("tag"), max_length=100, blank=True, db_index=True)
    created_at = models.DateTimeField(_("created at"), auto_now_add=True)
    updated_at = models.DateTimeField(_("updated at"), auto_now=True)

    class Meta:
        verbose_name = _("job")
        verbose_name_plural = _("jobs")
        constraints = [
            models.CheckConstraint(
                name="django_cron_tools_job_one_schedule",
                **{
                    _CHECK_CONSTRAINT_CONDITION: (
                        models.Q(cron_expression__isnull=False, run_at__isnull=True)
                        | models.Q(cron_expression__isnull=True, run_at__isnull=False)
                    )
                },
            ),
        ]
        indexes = [
            models.Index(
                fields=["enabled", "next_run_at"], name="django_cron_job_due_idx"
            ),
        ]
        permissions = [("run_job", _("Can run job manually"))]

    def clean(self):
        if self.cron_expression == "":
            self.cron_expression = None
        if (self.cron_expression is None) == (self.run_at is None):
            raise ValidationError(
                _("Set exactly one of cron expression and run at."), code="schedule"
            )
        if self.cron_expression is not None:
            try:
                cron.validate_expression(self.cron_expression)
            except ValidationError as exc:
                raise ValidationError({"cron_expression": exc}) from exc

    def validate_constraints(self, exclude=None):
        # clean() already reports a bad schedule; skip the check constraint so
        # the error is not reported twice.
        exclude = set(exclude or ()) | {"cron_expression", "run_at"}
        super().validate_constraints(exclude=exclude)

    def save(self, *args, **kwargs):
        self.full_clean()
        if self._state.adding:
            self.next_run_at = self._first_run_at(timezone.now())
        super().save(*args, **kwargs)

    def _first_run_at(self, now):
        if self.cron_expression is not None:
            return cron.next_occurrence(self.cron_expression, now)
        return self.run_at

    def run_now(self):
        """Ask a worker to run this job now; return the pending run (SPEC §6.8).

        The handler never runs in the calling process. The schedule is left
        alone, so this works on disabled and concluded jobs too.
        """
        return JobRun.objects.create(
            job=self,
            job_type=self.job_type,
            kwargs=copy.deepcopy(self.kwargs),
            status=JobRun.Status.PENDING,
            trigger=JobRun.Trigger.MANUAL,
        )


class Worker(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    hostname = models.CharField(_("hostname"), max_length=255)
    pid = models.PositiveIntegerField(_("PID"))
    executor = models.CharField(_("executor"), max_length=20)
    started_at = models.DateTimeField(_("started at"))
    last_seen_at = models.DateTimeField(_("last seen at"), db_index=True)
    stopped_at = models.DateTimeField(_("stopped at"), null=True, blank=True)

    class Meta:
        verbose_name = _("worker")
        verbose_name_plural = _("workers")


class JobRun(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", _("Pending")
        RUNNING = "running", _("Running")
        SUCCEEDED = "succeeded", _("Succeeded")
        FAILED = "failed", _("Failed")
        SKIPPED = "skipped", _("Skipped")

    class Trigger(models.TextChoices):
        SCHEDULE = "schedule", _("Schedule")
        RETRY = "retry", _("Retry")
        MANUAL = "manual", _("Manual")

    class FailureReason(models.TextChoices):
        EXCEPTION = "exception", _("Exception")
        TIMEOUT = "timeout", _("Timeout")
        INTERRUPTED = "interrupted", _("Interrupted")
        ABANDONED = "abandoned", _("Abandoned")
        NOT_REGISTERED = "not_registered", _("Not registered")
        INVALID_KWARGS = "invalid_kwargs", _("Invalid kwargs")

    job = models.ForeignKey(
        Job,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="runs",
        verbose_name=_("job"),
    )
    job_type = models.CharField(_("job type"), max_length=100)
    kwargs = models.JSONField(_("kwargs"), default=dict, blank=True)
    status = models.CharField(_("status"), max_length=20, choices=Status.choices)
    trigger = models.CharField(_("trigger"), max_length=20, choices=Trigger.choices)
    attempt = models.PositiveSmallIntegerField(_("attempt"), default=1)
    scheduled_for = models.DateTimeField(_("scheduled for"), null=True, blank=True)
    created_at = models.DateTimeField(_("created at"), auto_now_add=True)
    started_at = models.DateTimeField(_("started at"), null=True, blank=True)
    finished_at = models.DateTimeField(_("finished at"), null=True, blank=True)
    result = models.JSONField(_("result"), null=True, blank=True)
    failure_reason = models.CharField(
        _("failure reason"), max_length=20, choices=FailureReason.choices, blank=True
    )
    error = models.TextField(_("error"), blank=True)
    traceback = models.TextField(_("traceback"), blank=True)
    worker = models.ForeignKey(
        Worker,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name=_("worker"),
    )
    pid = models.PositiveIntegerField(_("PID"), null=True, blank=True)

    class Meta:
        verbose_name = _("job run")
        verbose_name_plural = _("job runs")
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["status"], name="django_cron_run_status_idx"),
            models.Index(fields=["job", "-created_at"], name="django_cron_run_job_idx"),
            models.Index(fields=["finished_at"], name="django_cron_run_finished_idx"),
        ]
