import logging

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext

from . import cron
from .context import log_extra
from .executors import ExecutionPool
from .liveness import mark_abandoned_runs, running_worker
from .models import Job, JobRun
from .retention import run_retention

logger = logging.getLogger(__name__)


def run_due_jobs(now=None):
    """Claim and execute pending manual runs, then every job due at ``now``.

    Returns the runs claimed, including those skipped by the overlap rule.
    This is the single pass that ``cron_tick`` performs (SPEC §8.2, §9.3).
    Runs execute with their configured executors, and the pass returns once
    all of them have finished.
    """
    runs = []
    # The heartbeat keeps the pass's worker alive while its runs execute, so
    # that an overlapping pass does not take them for abandoned (SPEC §7.4).
    with running_worker() as worker:
        this_pass = Pass(worker, now)
        mark_abandoned_runs()
        with ExecutionPool() as pool:
            while True:
                pool.wait_for_capacity()
                if (run := this_pass.claim_and_submit(pool)) is None:
                    break
                runs.append(run)
        run_retention(this_pass.now)
    return runs


class Pass:
    """One pass of a scheduler over the work to claim (SPEC §7.1, §8.2).

    The pass claims the manual runs requested by the time it started, then
    the jobs due at ``now``, which is that time unless it is injected, for
    tests (SPEC §9.3). Runs requested during the pass, such as by its own
    runs, are left to the next pass, so that a pass always ends.
    """

    def __init__(self, worker, now=None):
        self.worker = worker
        self.started_at = timezone.now()
        self.now = self.started_at if now is None else now

    def claim_and_submit(self, pool):
        """Claim the next run, and submit it to ``pool`` unless it was skipped.

        Return the run, or None once there is nothing left to claim.
        """
        run = self._claim_next()
        if run is not None and run.status == JobRun.Status.RUNNING:
            pool.submit(run)
        return run

    def _claim_next(self):
        """Claim a pending manual run, else a due job; None once neither remains.

        Manual runs are claimed before due jobs (SPEC §6.8).
        """
        while True:
            if (pending := _next_pending_run(self.started_at)) is not None:
                run = _claim_pending(pending, self.worker)
            elif (job := _next_due_job(self.now)) is not None:
                run = _claim(job, self.worker, self._time_of_claim())
            else:
                return None
            if run is not None:
                return run

    def _time_of_claim(self):
        """The time it is now by the pass's clock, which starts at ``now``.

        A claim moves the job on to its first occurrence after that time
        (SPEC §6.3), which the runs executed earlier in the pass delay.
        """
        return self.now + (timezone.now() - self.started_at)


def _next_pending_run(requested_by):
    return (
        JobRun.objects.filter(
            status=JobRun.Status.PENDING, created_at__lte=requested_by
        )
        .order_by("created_at", "pk")
        .first()
    )


def _claim_pending(run, worker):
    """Take a pending manual run (SPEC §6.8), or return None if it is gone."""
    with transaction.atomic():
        job = Job.objects.select_for_update().filter(pk=run.job_id).first()
        changes = {"worker": worker, **_start_or_skip(job)}
        claimed = JobRun.objects.filter(pk=run.pk, status=JobRun.Status.PENDING).update(
            **changes
        )
    if not claimed:
        return None
    run.job = job
    for field, value in changes.items():
        setattr(run, field, value)
    _warn_if_skipped(run)
    return run


def _next_due_job(now):
    return (
        Job.objects.filter(enabled=True, next_run_at__lte=now)
        .order_by("next_run_at", "pk")
        .first()
    )


def _claim(job, worker, now):
    """Take the job's due occurrence at ``now`` (SPEC §6.3), or None if it is gone."""
    scheduled_for = job.next_run_at
    if job.cron_expression is not None:
        try:
            new_next_run_at = cron.next_occurrence(job.cron_expression, now)
        except ValidationError as exc:
            _unschedule(job, exc)
            return None
    else:
        new_next_run_at = None
    with transaction.atomic():
        claimed = Job.objects.filter(
            pk=job.pk, enabled=True, next_run_at=scheduled_for
        ).update(next_run_at=new_next_run_at)
        if not claimed:
            return None
        # The update holds the job's row lock until the transaction ends, so
        # no other run of the job can start between the overlap check and the
        # creation of this run. The job may have changed since it was found
        # due, so it is read again under the lock, for the overlap check and
        # the run's fields. A changed schedule would have failed the update.
        job.refresh_from_db()
        run = JobRun.objects.create_for(
            job,
            trigger=(
                JobRun.Trigger.RETRY if job.retry_count > 0 else JobRun.Trigger.SCHEDULE
            ),
            attempt=job.retry_count + 1,
            scheduled_for=scheduled_for,
            next_run_at_after_claim=new_next_run_at,
            worker=worker,
            **_start_or_skip(job),
        )
    _warn_if_skipped(run)
    return run


def _unschedule(job, error):
    """Leave unscheduled a due job whose stored cron expression is invalid.

    Only QuerySet.update() and raw SQL can store one (SPEC §5.4). The job runs
    again once a save() gives it a valid expression, which reschedules it. The
    update is conditional, like a claim, so that a job fixed in the meantime
    is left alone.
    """
    unscheduled = Job.objects.filter(
        pk=job.pk, cron_expression=job.cron_expression, next_run_at=job.next_run_at
    ).update(next_run_at=None)
    if unscheduled:
        logger.error(
            "Job %s of %r cannot be scheduled, and will not run until its cron "
            "expression is fixed: %s",
            job.pk,
            job.job_type,
            " ".join(error.messages),
            extra={"job_id": job.pk, "job_type": job.job_type, "run_id": None},
        )


def start_manual_run(job_id, worker):
    """Create a manual run of the job ``job_id``, for ``worker`` to execute now.

    This is how ``cron_run --job`` runs a job (SPEC §8.3). The run starts, or
    is recorded as skipped if the overlap rule forbids it (SPEC §6.7), which is
    checked under the job's row lock. The job's ``next_run_at`` and
    ``retry_count`` are left alone. Raises Job.DoesNotExist.
    """
    with transaction.atomic():
        job = Job.objects.select_for_update().get(pk=job_id)
        run = JobRun.objects.create_for(
            job,
            trigger=JobRun.Trigger.MANUAL,
            worker=worker,
            **_start_or_skip(job),
        )
    _warn_if_skipped(run)
    return run


def _start_or_skip(job):
    """The fields of a run of ``job`` that is about to start (SPEC §6.7).

    The run starts, unless the job does not allow overlap and another of its
    runs is in progress, in which case it is recorded as skipped. The caller
    must hold the job's row lock. ``job`` is None for a manual run whose job
    was deleted, which has nothing to overlap with.
    """
    in_progress = None
    if job is not None and not job.allow_overlap:
        in_progress = job.run_in_progress()
    if in_progress is None:
        return {"status": JobRun.Status.RUNNING}
    return {
        "status": JobRun.Status.SKIPPED,
        "error": gettext("Run %(run)s of this job is still running.")
        % {"run": in_progress.pk},
        "finished_at": timezone.now(),
    }


def _warn_if_skipped(run):
    if run.status == JobRun.Status.SKIPPED:
        logger.warning(
            "Skipped run %s of job %s: %s",
            run.pk,
            run.job_id,
            run.error,
            extra=log_extra(run),
        )
