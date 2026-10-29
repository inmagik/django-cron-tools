"""Executing claimed runs with the executor of their handler (SPEC §7.2)."""

import logging
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from django import db

from . import registry
from .conf import cron_settings
from .exceptions import HandlerNotRegistered
from .execution import execute_run

logger = logging.getLogger(__name__)


def executor_for(run):
    """The handler entry's executor, otherwise ``CRON_TOOLS["EXECUTOR"]``."""
    try:
        return registry.get_entry(run.job_type).executor
    except HandlerNotRegistered:
        return cron_settings.EXECUTOR


class Executors:
    """The executors of one worker process, sharing its capacity (SPEC §7.2).

    The capacity is ``MAX_WORKERS`` concurrent runs, across all executors. A
    worker claims a run only when there is free capacity to execute it.
    """

    def __init__(self):
        self.capacity = cron_settings.MAX_WORKERS
        self._threads = ThreadPoolExecutor(max_workers=self.capacity)
        self._in_flight = set()

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self._threads.shutdown(wait=True)

    @property
    def free_capacity(self):
        self._in_flight = {future for future in self._in_flight if not future.done()}
        return self.capacity - len(self._in_flight)

    def wait_for_capacity(self):
        while self.free_capacity < 1:
            wait(self._in_flight, return_when=FIRST_COMPLETED)

    def submit(self, run):
        """Execute ``run`` with its executor.

        A sequential run executes in the calling thread, so nothing new is
        claimed until it finishes.
        """
        if executor_for(run) == "thread":
            self._in_flight.add(self._threads.submit(_execute_in_thread, run))
        else:
            execute_run(run)


def _execute_in_thread(run):
    # Pool threads outlive their runs, and Django connections are per thread.
    db.close_old_connections()
    try:
        execute_run(run)
    except Exception:  # the pool would keep it in a future nobody reads
        logger.exception(
            "Run %s could not be executed.",
            run.pk,
            extra={"job_id": run.job_id, "job_type": run.job_type, "run_id": run.pk},
        )
    finally:
        db.connections.close_all()
