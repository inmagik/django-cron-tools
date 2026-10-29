"""Executing claimed runs with the executor of their handler (SPEC §7.2)."""

import logging
import subprocess
import time
import traceback
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from django import db

from . import registry
from .conf import Executor, cron_settings
from .context import log_extra
from .exceptions import ChildProcessFailed, HandlerNotRegistered, RunTimeout
from .execution import execute_run, record_failure_outside_run
from .models import JobRun

logger = logging.getLogger(__name__)


def executor_for(run):
    """The handler entry's executor, otherwise ``CRON_TOOLS["EXECUTOR"]``."""
    try:
        return registry.get_entry(run.job_type).executor
    except HandlerNotRegistered:
        return cron_settings.EXECUTOR


def timeout_for(run):
    """The handler entry's timeout, otherwise ``DEFAULT_TIMEOUT`` (SPEC §7.3)."""
    try:
        return registry.get_entry(run.job_type).timeout
    except HandlerNotRegistered:
        return cron_settings.DEFAULT_TIMEOUT


class ExecutionPool:
    """Where the runs of one worker process execute, within its capacity (SPEC §7.2).

    Each run executes with its executor, the strategy of SPEC §2. The capacity
    is ``MAX_WORKERS`` concurrent runs, across all executors. A worker claims
    a run only when there is free capacity to execute it.
    """

    def __init__(self):
        self.capacity = cron_settings.MAX_WORKERS
        self._threads = ThreadPoolExecutor(max_workers=self.capacity)
        self._in_flight = set()
        self._children = []

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.shutdown()

    def shutdown(self, wait=True):
        """Release the pool threads, once the runs in flight end if ``wait``."""
        self._threads.shutdown(wait=wait)

    @property
    def free_capacity(self):
        self._in_flight = {future for future in self._in_flight if not future.done()}
        self._children = [child for child in self._children if child.is_alive()]
        return self.capacity - len(self._in_flight)

    def wait_for_capacity(self):
        while self.free_capacity < 1:
            wait(self._in_flight, return_when=FIRST_COMPLETED)

    def wait_for_runs(self, timeout=None):
        """Wait up to ``timeout`` seconds for the runs in flight to end.

        Return whether they have all ended.
        """
        return not wait(self._in_flight, timeout).not_done

    def submit(self, run):
        """Execute ``run`` with its executor.

        A sequential run executes in the calling thread, so nothing new is
        claimed until it finishes. A process run executes in a child process,
        which a pool thread supervises: the run takes a capacity slot until the
        child has exited and its failure, if any, is recorded.
        """
        executor = executor_for(run)
        if executor == Executor.THREAD:
            self._in_flight.add(self._threads.submit(_in_thread, execute_run, run))
        elif executor == Executor.PROCESS:
            try:
                child = _Child(run)
            except OSError as exc:
                record_failure_outside_run(
                    run,
                    JobRun.FailureReason.EXCEPTION,
                    exc,
                    formatted_traceback=traceback.format_exc(),
                )
            else:
                self._children.append(child)
                self._in_flight.add(
                    self._threads.submit(_in_thread, child.supervise, run)
                )
        else:
            execute_run(run)

    def stop_children(self):
        """Stop the children of the process runs still executing (SPEC §7.5).

        Each child gets SIGTERM, then SIGKILL if it is still alive after
        KILL_GRACE. This returns once they have all exited. Their runs are left
        running, for the shutdown to fail as interrupted.
        """
        children = [child for child in self._children if child.is_alive()]
        for child in children:
            child.stopped = True
        _terminate(children)


def _in_thread(work, run):
    """Call ``work(run)`` in a pool thread: execute the run, or supervise it."""
    # Pool threads outlive their runs, and Django connections are per thread.
    db.close_old_connections()
    try:
        work(run)
    except Exception:  # the pool would keep it in a future nobody reads
        logger.exception("Run %s could not be executed.", run.pk, extra=log_extra(run))
    finally:
        db.connections.close_all()


class _Child:
    """The child process that executes a ``process`` run (SPEC §7.2).

    It inherits the environment, stdout and stderr. It gets a session of its
    own, so that signals for the worker's process group, such as a Ctrl-C in a
    terminal, do not reach it: the worker stops its children (SPEC §7.5).
    """

    def __init__(self, run):
        self.process = subprocess.Popen(
            [*cron_settings.PROCESS_COMMAND, "--run", str(run.pk)],
            start_new_session=True,
        )
        # Whether ExecutionPool.stop_children() stopped it.
        self.stopped = False

    def is_alive(self):
        return self.process.poll() is None

    def supervise(self, run):
        """Wait for the child to exit, stopping it at the run's timeout (SPEC §7.3).

        The child records the run's outcome, unless it is stopped or crashes
        first. The run then fails here, with reason ``timeout`` or
        ``exception``, and ``run`` is left holding its outcome.
        """
        timeout = timeout_for(run)
        try:
            self.process.wait(timeout)
        except subprocess.TimeoutExpired:
            _terminate([self])
            reason = JobRun.FailureReason.TIMEOUT
            exception = RunTimeout(f"The run exceeded its timeout of {timeout}s.")
            error = None
        else:
            if self.stopped:  # the shutdown fails the run as interrupted
                return
            reason = JobRun.FailureReason.EXCEPTION
            error = f"Child process exited with code {self.process.returncode}"
            exception = ChildProcessFailed(error)
        run.refresh_from_db()
        if run.status == JobRun.Status.RUNNING:
            record_failure_outside_run(run, reason, exception, error=error)


def _terminate(children):
    """Send SIGTERM to ``children``, then SIGKILL to those alive after KILL_GRACE."""
    for child in children:
        child.process.terminate()
    deadline = time.monotonic() + cron_settings.KILL_GRACE
    for child in children:
        try:
            child.process.wait(max(deadline - time.monotonic(), 0))
        except subprocess.TimeoutExpired:
            child.process.kill()
            child.process.wait()
