import logging
import os
import socket

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext

from . import cron
from .conf import cron_settings
from .context import log_extra
from .executors import Executors
from .models import Job, JobRun, Worker
from .retention import run_retention

logger = logging.getLogger(__name__)


def run_due_jobs(now=None):
    """Claim and execute pending manual runs, then every job due at ``now``.

    Returns the runs claimed, including those skipped by the overlap rule.
    This is the single pass that ``cron_tick`` performs (SPEC §8.2, §9.3).
    Runs execute with their configured executors, and the pass returns once
    all of them have finished.
    """
    if now is None:
        now = timezone.now()
    started_at = timezone.now()
    worker = Worker.objects.create(
        hostname=socket.gethostname(),
        pid=os.getpid(),
        executor=cron_settings.EXECUTOR,
        started_at=started_at,
        last_seen_at=started_at,
    )
    runs = []
    try:
        with Executors() as executors:
            while True:
                executors.wait_for_capacity()
                run = _claim_next(worker, now)
                if run is None:
                    break
                if run.status == JobRun.Status.RUNNING:
                    executors.submit(run)
                runs.append(run)
        run_retention(now)
    finally:
        worker.stopped_at = timezone.now()
        worker.save(update_fields=["stopped_at"])
    return runs


def _claim_next(worker, now):
    """Claim a pending manual run, else a due job; None once neither remains.

    Manual runs are claimed before due jobs (SPEC §6.8).
    """
    while True:
        if (pending := _next_pending_run()) is not None:
            run = _claim_pending(pending, worker)
        elif (job := _next_due_job(now)) is not None:
            run = _claim(job, worker, now)
        else:
            return None
        if run is not None:
            return run


def _next_pending_run():
    return (
        JobRun.objects.filter(status=JobRun.Status.PENDING)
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
    """Take the job's due occurrence (SPEC §6.3), or return None if it is gone."""
    scheduled_for = job.next_run_at
    if job.cron_expression is not None:
        new_next_run_at = cron.next_occurrence(job.cron_expression, now)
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
        run = JobRun.objects.create(
            job=job,
            job_type=job.job_type,
            kwargs=job.kwargs,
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


def start_manual_run(job_id):
    """Create a manual run of the job ``job_id``, to be executed right away.

    This is how ``cron_run --job`` runs a job (SPEC §8.3). The run starts, or
    is recorded as skipped if the overlap rule forbids it (SPEC §6.7), which is
    checked under the job's row lock. The job's ``next_run_at`` and
    ``retry_count`` are left alone. Raises Job.DoesNotExist.
    """
    with transaction.atomic():
        job = Job.objects.select_for_update().get(pk=job_id)
        run = JobRun.objects.create(
            job=job,
            job_type=job.job_type,
            kwargs=job.kwargs,
            trigger=JobRun.Trigger.MANUAL,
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
        in_progress = (
            job.runs.filter(status=JobRun.Status.RUNNING).order_by("created_at").first()
        )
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
