"""The long-running scheduler of ``cron_worker`` (SPEC §7.1, §7.5)."""

import queue
import signal
import time
from datetime import timedelta

from django.utils import timezone
from django.utils.translation import gettext

from . import registry
from .conf import cron_settings
from .exceptions import RunInterrupted
from .execution import _run_wrappers, record_failure
from .executors import Executors, executor_for
from .liveness import mark_abandoned_runs, running_worker
from .models import JobRun
from .retention import run_retention
from .scheduler import _claim_next

# The signals that ask a worker to shut down (SPEC §7.5).
STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT)

# How often the loop runs retention (SPEC §12).
RETENTION_INTERVAL = timedelta(hours=1)


def run_worker():
    """Schedule and execute runs until SIGTERM or SIGINT, then shut down (SPEC §7).

    Return whether every run of the worker has ended. A run executing in a
    thread cannot be stopped: if it outlives the shutdown, it is recorded as
    interrupted, but goes on executing until the process exits.
    """
    with running_worker() as worker:
        executors = Executors()
        WorkerLoop(worker, executors).run()
        ended = executors.wait_for_runs(timeout=0)
        executors.shutdown(wait=False)
    return ended


class _GraceExpired(KeyboardInterrupt):
    """The shutdown grace ended while a run executed in the main thread.

    It is a KeyboardInterrupt because code expects to be interrupted by one:
    psycopg, for one, then cancels the query in progress.
    """


class WorkerLoop:
    """The main loop of a worker, which polls for work (SPEC §7.1)."""

    def __init__(self, worker, executors):
        self.worker = worker
        self.executors = executors
        self._retention_ran_at = None
        self._stopping = False
        self._grace_ends_at = None
        self._in_sequential_run = False
        # The stop signal handler puts the signal here, to wake the loop up.
        # A SimpleQueue, unlike an Event, can be used from a signal handler.
        self._stop_signals = queue.SimpleQueue()

    def run(self):
        """Poll every POLL_INTERVAL until a stop signal, then shut down (SPEC §7.5).

        Once the signal arrives, nothing new is claimed. The runs in flight
        have SHUTDOWN_GRACE to end, then the children of process runs are
        stopped, and the worker's runs still running fail as interrupted.
        """
        handlers = dict.fromkeys(STOP_SIGNALS, self._stop)
        handlers[signal.SIGALRM] = self._end_grace
        previous = {
            signum: signal.signal(signum, handler)
            for signum, handler in handlers.items()
        }
        try:
            registry.import_handlers()
            try:
                while not self._stopping:
                    started = time.monotonic()
                    self.poll()
                    self._sleep(
                        cron_settings.POLL_INTERVAL - (time.monotonic() - started)
                    )
                self.executors.wait_for_runs(
                    max(self._grace_ends_at - time.monotonic(), 0)
                )
            except _GraceExpired:
                pass
            finally:
                signal.setitimer(signal.ITIMER_REAL, 0)
                self.executors.stop_children()
                _fail_interrupted_runs(self.worker)
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)

    def poll(self, now=None):
        """Do one pass of the main loop (SPEC §7.1).

        Abandoned runs are marked, then pending manual runs and jobs due at
        ``now`` are claimed, up to the free capacity, and each claimed run is
        submitted to its executor. Last, retention runs if it has not run for
        RETENTION_INTERVAL.
        """
        if now is None:
            now = timezone.now()
        mark_abandoned_runs()
        while not self._stopping and self.executors.free_capacity > 0:
            run = _claim_next(self.worker, now)
            if run is None:
                break
            if run.status == JobRun.Status.RUNNING:
                self._submit(run)
        if (
            self._retention_ran_at is None
            or now - self._retention_ran_at >= RETENTION_INTERVAL
        ):
            run_retention(now)
            self._retention_ran_at = now

    def _submit(self, run):
        if executor_for(run) != "sequential":
            self.executors.submit(run)
            return
        # The run executes in this thread, which cannot wait for it to end:
        # the alarm at the end of the grace interrupts it instead.
        self._in_sequential_run = True
        try:
            self.executors.submit(run)
        finally:
            self._in_sequential_run = False

    def _sleep(self, seconds):
        """Sleep for ``seconds``, or until a stop signal arrives."""
        if seconds > 0:
            try:
                self._stop_signals.get(timeout=seconds)
            except queue.Empty:
                pass

    def _stop(self, signum, frame):
        """Stop claiming, and give the runs in flight SHUTDOWN_GRACE to end."""
        if self._stopping:
            return
        self._stopping = True
        grace = cron_settings.SHUTDOWN_GRACE
        self._grace_ends_at = time.monotonic() + grace
        # setitimer() takes 0 to mean no alarm.
        signal.setitimer(signal.ITIMER_REAL, max(grace, 0.001))
        self._stop_signals.put(signum)

    def _end_grace(self, signum, frame):
        if self._in_sequential_run:
            raise _GraceExpired


def _fail_interrupted_runs(worker):
    """Fail the runs of ``worker`` still running as interrupted (SPEC §7.5).

    The retry rules apply, and this process sends ``job_failed`` with
    RunInterrupted.
    """
    interrupted = (
        JobRun.objects.filter(status=JobRun.Status.RUNNING, worker=worker)
        .select_related("job")
        .order_by("pk")
    )
    for run in interrupted:
        # Recorded inside the run wrappers, as if the run had failed itself.
        with _run_wrappers(run):
            record_failure(
                run,
                JobRun.FailureReason.INTERRUPTED,
                RunInterrupted(
                    gettext("Worker %(worker)s shut down before the run completed.")
                    % {"worker": worker.pk}
                ),
            )
