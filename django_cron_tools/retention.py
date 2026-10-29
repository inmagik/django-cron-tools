"""Deletion of old runs, concluded jobs and dead workers (SPEC §12)."""

from datetime import timedelta

from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from .conf import cron_settings
from .models import Job, JobRun, Worker

BATCH_SIZE = 1000

WORKER_RETENTION = timedelta(hours=24)

TERMINAL_STATUSES = [
    JobRun.Status.SUCCEEDED,
    JobRun.Status.FAILED,
    JobRun.Status.SKIPPED,
]


def run_retention(now=None, *, batch_size=BATCH_SIZE):
    """Delete old runs, concluded jobs and dead workers (SPEC §12).

    Rows go ``batch_size`` at a time, to keep locks short. Nothing is deleted
    when ``RUN_RETENTION_DAYS`` is ``None``.
    """
    days = cron_settings.RUN_RETENTION_DAYS
    if days is None:
        return
    if now is None:
        now = timezone.now()
    cutoff = now - timedelta(days=days)
    # Jobs go first: a job is judged by its last run, which the run rule
    # below would otherwise delete, leaving only updated_at to go by.
    _delete_in_batches(_expired_jobs(cutoff), batch_size)
    _delete_in_batches(_expired_runs(cutoff), batch_size)
    _delete_in_batches(_expired_workers(now), batch_size)


def _expired_runs(cutoff):
    return JobRun.objects.filter(
        Q(status__in=TERMINAL_STATUSES, finished_at__lt=cutoff)
        | Q(status=JobRun.Status.PENDING, created_at__lt=cutoff)
    )


def _expired_jobs(cutoff):
    """Concluded one-shot jobs whose runs all finished before ``cutoff``.

    A concluded job without runs goes by its ``updated_at`` instead.
    """
    runs = JobRun.objects.filter(job=OuterRef("pk"))
    # "No pending or running run, and the last run finished before the
    # cutoff" means no run without a finished_at before the cutoff: pending
    # and running runs have no finished_at.
    return Job.objects.filter(
        ~Exists(runs.filter(Q(finished_at__isnull=True) | Q(finished_at__gte=cutoff))),
        Q(Exists(runs)) | Q(updated_at__lt=cutoff),
        run_at__isnull=False,
        next_run_at__isnull=True,
    )


def _expired_workers(now):
    """Workers last seen more than WORKER_RETENTION before ``now``.

    A worker alive by the clock is kept, whatever ``now`` is: a pass with a
    ``now`` injected days ahead, for tests, must not delete its own worker.
    """
    return Worker.objects.filter(last_seen_at__lt=now - WORKER_RETENTION).exclude(
        pk__in=Worker.objects.alive()
    )


def _delete_in_batches(queryset, batch_size):
    while pks := list(queryset.values_list("pk", flat=True)[:batch_size]):
        # Filtering on the queryset again skips rows that stopped matching
        # since they were selected, such as a job that got a manual run.
        queryset.filter(pk__in=pks).delete()
