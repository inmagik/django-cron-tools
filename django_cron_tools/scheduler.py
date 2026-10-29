import os
import socket

from django.db import transaction
from django.utils import timezone

from . import cron
from .conf import cron_settings
from .executors import Executors
from .models import Job, JobRun, Worker


def run_due_jobs(now=None):
    """Claim and execute every job due at ``now``; return the runs created.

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
                executors.submit(run)
                runs.append(run)
    finally:
        worker.stopped_at = timezone.now()
        worker.save(update_fields=["stopped_at"])
    return runs


def _claim_next(worker, now):
    """Claim the next due occurrence, or return None once nothing is due."""
    while (job := _next_due_job(now)) is not None:
        run = _claim(job, worker, now)
        if run is not None:
            return run
    return None


def _next_due_job(now):
    return (
        Job.objects.filter(enabled=True, next_run_at__lte=now)
        .order_by("next_run_at", "pk")
        .first()
    )


def _claim(job, worker, now):
    """Take the job's due occurrence (SPEC §6.3), or return None if it is gone."""
    if job.cron_expression is not None:
        new_next_run_at = cron.next_occurrence(job.cron_expression, now)
    else:
        new_next_run_at = None
    with transaction.atomic():
        claimed = Job.objects.filter(
            pk=job.pk, enabled=True, next_run_at=job.next_run_at
        ).update(next_run_at=new_next_run_at)
        if not claimed:
            return None
        return JobRun.objects.create(
            job=job,
            job_type=job.job_type,
            kwargs=job.kwargs,
            status=JobRun.Status.RUNNING,
            trigger=JobRun.Trigger.SCHEDULE,
            scheduled_for=job.next_run_at,
            worker=worker,
        )
