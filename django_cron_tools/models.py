import copy
import uuid
from contextlib import contextmanager
from datetime import timedelta

import django
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from . import cron, registry
from .conf import cron_settings
from .exceptions import HandlerNotRegistered
from .invocation import validate_job_type_and_kwargs

# CheckConstraint's `check` argument was renamed to `condition` in Django 5.1.
_CHECK_CONSTRAINT_CONDITION = "condition" if django.VERSION >= (5, 1) else "check"

# The fields whose changes make Job.save() recompute next_run_at (SPEC §6.9).
_SCHEDULE_FIELDS = frozenset({"cron_expression", "run_at", "enabled"})

# The fields that Job.save() writes only when it recomputes them (SPEC §6.9).
# Otherwise the scheduler owns them, and a save must not undo a claim or retry.
_MANAGED_FIELDS = frozenset({"next_run_at", "retry_count"})


def _schedule_fields_in(fields):
    """The schedule fields among ``fields``, or all of them if ``fields`` is None."""
    return _SCHEDULE_FIELDS if fields is None else _SCHEDULE_FIELDS & set(fields)


# The concluded jobs: one-shot jobs with no further runs scheduled (SPEC §2).
_CONCLUDED = models.Q(run_at__isnull=False, next_run_at__isnull=True)


class JobQuerySet(models.QuerySet):
    def concluded(self):
        """One-shot jobs with no further runs scheduled (SPEC §2)."""
        return self.filter(_CONCLUDED)

    def not_concluded(self):
        return self.exclude(_CONCLUDED)


class JobManager(models.Manager.from_queryset(JobQuerySet)):
    def schedule(self, job_type, *, cron=None, run_at=None, kwargs=None, **fields):
        """Create a recurring job (``cron``) or a one-shot job (``run_at``) (SPEC §9.1).

        ``fields`` are any other Job fields. The job is saved through save(), so
        it is fully validated.
        """
        if (cron is None) == (run_at is None):
            raise TypeError("schedule() takes exactly one of cron and run_at.")
        return self.create(
            job_type=job_type,
            cron_expression=cron,
            run_at=run_at,
            kwargs={} if kwargs is None else kwargs,
            **fields,
        )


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

    objects = JobManager()

    # The fields whose checks clean_fields() skips, set by skipping_checks_of().
    _unchecked_fields = frozenset()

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

    def __str__(self):
        """``name``, else the handler label and the schedule (SPEC §4.1)."""
        if self.name:
            return self.name
        try:
            label = str(registry.get_entry(self.job_type).label)
        except HandlerNotRegistered:
            label = self.job_type
        schedule = self.describe_schedule(
            lambda run_at: cron.localtime(run_at).strftime("%Y-%m-%d %H:%M")
        )
        return label if schedule is None else f"{label} ({schedule})"

    def describe_schedule(self, format_run_at):
        """The cron expression, or ``at <run_at>`` for a one-shot job.

        ``format_run_at`` turns ``run_at`` into text. None if the job has
        neither, as a job being edited may.
        """
        if self.is_recurring:
            return self.cron_expression
        if self.is_one_shot:
            return gettext("at %(run_at)s") % {"run_at": format_run_at(self.run_at)}
        return None

    def clean_fields(self, exclude=None):
        """Validate each field, then check that the job can run (SPEC §5.4).

        A check that reads a field that failed its own validation is skipped,
        so that the field shows only its own error. So is one that reads a
        field named by skipping_checks_of().
        """
        errors = {}
        try:
            super().clean_fields(exclude=exclude)
        except ValidationError as exc:
            errors = exc.update_error_dict(errors)
        if self.cron_expression == "":
            self.cron_expression = None
        try:
            self._check_can_run(unchecked=errors.keys() | self._unchecked_fields)
        except ValidationError as exc:
            errors = exc.update_error_dict(errors)
        if errors:
            raise ValidationError(errors)

    @contextmanager
    def skipping_checks_of(self, fields):
        """Within the block, skip the checks of clean_fields() that read ``fields``.

        For a form that validates the job: a field that failed on the form does
        not reach the job, which keeps its earlier value, so the checks that
        read it would check that value instead of the one typed.
        """
        self._unchecked_fields = frozenset(fields)
        try:
            yield
        finally:
            del self._unchecked_fields

    def _check_can_run(self, unchecked):
        """Check that the job can run, in the order of SPEC §5.4.

        The checks that read a field of ``unchecked`` are skipped. The first
        check that fails raises, under the field it is about.
        """
        if unchecked.isdisjoint({"cron_expression", "run_at"}) and (
            (self.cron_expression is None) == (self.run_at is None)
        ):
            raise ValidationError(
                _("Set exactly one of cron expression and run at."), code="schedule"
            )
        if "cron_expression" not in unchecked and self.cron_expression is not None:
            try:
                cron.validate_expression(self.cron_expression)
            except ValidationError as exc:
                raise ValidationError({"cron_expression": exc}) from exc
        validate_job_type_and_kwargs(self.job_type, self.kwargs, unchecked)

    def validate_constraints(self, exclude=None):
        # clean_fields() already reports a bad schedule; skip the check constraint so
        # the error is not reported twice.
        exclude = set(exclude or ()) | {"cron_expression", "run_at"}
        super().validate_constraints(exclude=exclude)

    @classmethod
    def from_db(cls, db, field_names, values, **kwargs):
        job = super().from_db(db, field_names, values, **kwargs)
        job._remember_stored_schedule()
        return job

    def refresh_from_db(self, using=None, fields=None, **kwargs):
        super().refresh_from_db(using=using, fields=fields, **kwargs)
        self._remember_stored_schedule(fields)

    def save(self, *args, update_fields=None, **kwargs):
        """Validate the job, recompute ``next_run_at`` if needed, and save it.

        ``next_run_at`` and ``retry_count`` are written only when this save
        recomputes them. Otherwise the database keeps what the scheduler last
        wrote there, even if the caller assigned them or listed them in
        ``update_fields``. With ``update_fields``, only the schedule fields it
        lists can trigger the recomputation, which then adds the two fields.

        QuerySet.update(), bulk_create(), bulk_update() and raw SQL bypass both
        validation and recomputation (SPEC §5.4).
        """
        if update_fields is not None:
            update_fields = set(update_fields)
        self.full_clean()
        if self._is_rescheduled(update_fields):
            self.next_run_at = self._first_run_at(timezone.now())
            self.retry_count = 0
            if update_fields is not None:
                update_fields |= _MANAGED_FIELDS
        else:
            if update_fields is None:
                update_fields = {
                    field.name
                    for field in self._meta.concrete_fields
                    if not field.primary_key
                }
            update_fields -= _MANAGED_FIELDS
        super().save(*args, update_fields=update_fields, **kwargs)
        self._remember_stored_schedule(update_fields)

    def _remember_stored_schedule(self, fields=None):
        """Record the schedule fields among ``fields`` as the database holds them.

        Deferred fields are skipped, so that recording them does not load them.
        """
        loaded = vars(self)
        self._stored_schedule = {
            **getattr(self, "_stored_schedule", {}),
            **{
                name: loaded[name]
                for name in _schedule_fields_in(fields)
                if name in loaded
            },
        }

    def _is_rescheduled(self, update_fields):
        """Whether saving ``update_fields`` must recompute ``next_run_at`` (SPEC §6.9).

        That is when the job is being created (a copy with a cleared pk counts),
        when ``cron_expression`` or ``run_at`` is saved with a new value, or when
        ``enabled`` is saved going from false to true. Values are compared with
        those loaded from the database; values that were not recorded, such as
        those of deferred fields, or all of them for a job that bulk_create()
        returned, are read now.
        """
        if self._state.adding or self.pk is None:
            return True
        names = _schedule_fields_in(update_fields)
        stored = getattr(self, "_stored_schedule", {})
        if missing := names - stored.keys():
            row = type(self)._base_manager.using(self._state.db).filter(pk=self.pk)
            stored = {**stored, **row.values(*missing).get()}
        changed = {name for name in names if getattr(self, name) != stored[name]}
        return bool(changed - {"enabled"}) or ("enabled" in changed and self.enabled)

    def _first_run_at(self, now):
        """The first occurrence after ``now``, or ``run_at`` for a one-shot job."""
        if self.cron_expression is not None:
            return cron.next_occurrence(self.cron_expression, now)
        return self.run_at

    @property
    def is_recurring(self):
        return self.cron_expression is not None

    @property
    def is_one_shot(self):
        return self.run_at is not None

    @property
    def is_concluded(self):
        """A one-shot job with no further runs scheduled (SPEC §2).

        This is what JobQuerySet.concluded() selects.
        """
        return self.is_one_shot and self.next_run_at is None

    def run_now(self):
        """Ask a scheduler to run this job now; return the pending run (SPEC §6.8).

        The handler never runs in the calling process. The schedule is left
        alone, so this works on disabled and concluded jobs too.
        """
        return JobRun.objects.create_for(
            self, status=JobRun.Status.PENDING, trigger=JobRun.Trigger.MANUAL
        )

    def run_in_progress(self):
        """The oldest of the job's runs that are running, or None."""
        return (
            self.runs.filter(status=JobRun.Status.RUNNING)
            .order_by("created_at")
            .first()
        )


def _seen_alive_since(now=None):
    """The oldest ``last_seen_at`` of a worker alive at ``now`` (SPEC §4.3)."""
    if now is None:
        now = timezone.now()
    return now - timedelta(seconds=cron_settings.WORKER_TIMEOUT)


class WorkerQuerySet(models.QuerySet):
    def alive(self, now=None):
        """The workers alive at ``now``: not stopped, and seen within WORKER_TIMEOUT."""
        return self.filter(stopped_at=None, last_seen_at__gte=_seen_alive_since(now))

    def schedulers(self):
        """The workers of ``cron_worker`` and ``cron_tick``, which claim work."""
        return self.filter(is_scheduler=True)


class Worker(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    hostname = models.CharField(_("hostname"), max_length=255)
    pid = models.PositiveIntegerField(_("PID"))
    executor = models.CharField(_("executor"), max_length=20)
    # False for the worker of cron_run, which executes only its own run: its
    # heartbeat keeps that run from being taken for abandoned (SPEC §7.4), but
    # it claims nothing, so it does not count as a live scheduler (SPEC §8.4).
    is_scheduler = models.BooleanField(_("scheduler"), default=True)
    started_at = models.DateTimeField(_("started at"))
    last_seen_at = models.DateTimeField(_("last seen at"), db_index=True)
    stopped_at = models.DateTimeField(_("stopped at"), null=True, blank=True)

    objects = WorkerQuerySet.as_manager()

    class Meta:
        verbose_name = _("worker")
        verbose_name_plural = _("workers")

    def __str__(self):
        return gettext("%(hostname)s (PID %(pid)s)") % {
            "hostname": self.hostname,
            "pid": self.pid,
        }

    @property
    def is_alive(self):
        """Not stopped, and seen within WORKER_TIMEOUT (SPEC §4.3)."""
        return self.stopped_at is None and self.last_seen_at >= _seen_alive_since()


class JobRunManager(models.Manager):
    def create_for(self, job, **fields):
        """Create a run of ``job``, with snapshots of its job type and kwargs.

        ``fields`` are the run's other fields (SPEC §4.2).
        """
        return self.create(
            job=job, job_type=job.job_type, kwargs=copy.deepcopy(job.kwargs), **fields
        )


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
    # The job's next_run_at as the claim of this run left it. A failed run is
    # retried only if the job still holds this value (SPEC §6.6).
    next_run_at_after_claim = models.DateTimeField(
        _("next run at after claim"), null=True, blank=True, editable=False
    )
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

    objects = JobRunManager()

    class Meta:
        verbose_name = _("job run")
        verbose_name_plural = _("job runs")
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["status"], name="django_cron_run_status_idx"),
            models.Index(fields=["job", "-created_at"], name="django_cron_run_job_idx"),
            models.Index(fields=["finished_at"], name="django_cron_run_finished_idx"),
        ]

    def __str__(self):
        return gettext("Run %(id)s (%(job_type)s)") % {
            "id": self.pk,
            "job_type": self.job_type,
        }

    @property
    def duration(self):
        """How long the run took, as a timedelta, or None until it has finished."""
        if self.started_at is None or self.finished_at is None:
            return None
        return self.finished_at - self.started_at
