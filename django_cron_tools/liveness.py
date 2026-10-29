"""Worker liveness: the heartbeat and abandoned runs (SPEC §4.3, §7.4)."""

import logging
import os
import socket
import threading
from contextlib import contextmanager

from django import db
from django.utils import timezone
from django.utils.translation import gettext

from .conf import cron_settings
from .exceptions import RunAbandoned
from .execution import _run_wrappers, record_failure
from .models import JobRun, Worker

logger = logging.getLogger(__name__)


@contextmanager
def running_worker(executor=None, *, is_scheduler=True):
    """Register this process as a Worker for the duration of the block.

    The worker is created when the block is entered, kept alive by a heartbeat
    thread while the block executes, and stopped when it is left. ``executor``
    is the worker's default executor, ``CRON_TOOLS["EXECUTOR"]`` if None.
    ``is_scheduler`` is False for a process that claims no work, but executes
    a run of its own (``cron_run``).
    """
    started_at = timezone.now()
    worker = Worker.objects.create(
        hostname=socket.gethostname(),
        pid=os.getpid(),
        executor=cron_settings.EXECUTOR if executor is None else executor,
        is_scheduler=is_scheduler,
        started_at=started_at,
        last_seen_at=started_at,
    )
    try:
        with _Heartbeat(worker):
            yield worker
    finally:
        worker.stopped_at = timezone.now()
        worker.save(update_fields=["stopped_at"])


class _Heartbeat:
    """Updates a worker's ``last_seen_at`` every HEARTBEAT_INTERVAL (SPEC §7.4).

    It beats from a dedicated thread, so that a long run executing in the main
    thread does not make the worker look dead.
    """

    def __init__(self, worker):
        self._worker = worker
        self._stopped = threading.Event()
        self._thread = threading.Thread(
            target=self._beat, name=f"cron-heartbeat-{worker.pk}", daemon=True
        )

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc_info):
        self._stopped.set()
        self._thread.join()

    def _beat(self):
        try:
            while not self._stopped.wait(cron_settings.HEARTBEAT_INTERVAL):
                # Connections are per thread; this one may have gone stale
                # since the last beat.
                db.close_old_connections()
                try:
                    Worker.objects.filter(pk=self._worker.pk).update(
                        last_seen_at=timezone.now()
                    )
                except db.DatabaseError:
                    # A missed beat; the next one may get through.
                    logger.warning(
                        "Worker %s could not record its heartbeat.",
                        self._worker.pk,
                        exc_info=True,
                    )
        finally:
            db.connections.close_all()


def mark_abandoned_runs(now=None):
    """Fail every running run whose worker is not alive at ``now`` (SPEC §7.4).

    Those are the runs that have no worker, or whose worker has stopped or
    has not been seen for WORKER_TIMEOUT. Each one fails with reason
    ``abandoned``, the retry rules apply, and this process sends
    ``job_failed`` with RunAbandoned.
    """
    if now is None:
        now = timezone.now()
    abandoned = (
        JobRun.objects.filter(status=JobRun.Status.RUNNING)
        .exclude(worker__in=Worker.objects.alive(now))
        .select_related("job", "worker")
        .order_by("pk")
    )
    for run in abandoned:
        # Recorded inside the run wrappers, as if the run had failed itself.
        with _run_wrappers(run):
            record_failure(
                run, JobRun.FailureReason.ABANDONED, RunAbandoned(_why_abandoned(run))
            )


def _why_abandoned(run):
    worker = run.worker
    if worker is None:
        return gettext("The run has no worker.")
    if worker.stopped_at is not None:
        return gettext("Worker %(worker)s stopped at %(stopped_at)s.") % {
            "worker": worker.pk,
            "stopped_at": worker.stopped_at.isoformat(),
        }
    return gettext("Worker %(worker)s was last seen at %(last_seen_at)s.") % {
        "worker": worker.pk,
        "last_seen_at": worker.last_seen_at.isoformat(),
    }
