"""Failures that the library itself detects (SPEC §9.5).

They are the ``exception`` argument of ``job_failed`` for those failures
(SPEC §10.1).
"""

from django.core.exceptions import ValidationError


class HandlerNotRegistered(Exception):
    """The job type has no entry in ``CRON_TOOLS["HANDLERS"]``."""


class InvalidKwargs(ValidationError):
    """The kwargs cannot be passed to the handler (SPEC §5.4, checks 5 and 6).

    It is a ValidationError so that saving a job can report it under ``kwargs``.
    """

    def __str__(self):
        return "; ".join(self.messages)


class RunTimeout(Exception):
    """The ``process`` executor killed the run's child after its timeout."""


class RunInterrupted(Exception):
    """``cron_worker`` shut down before the run completed."""


class RunAbandoned(Exception):
    """The worker running the run stopped heartbeating."""


class ChildProcessFailed(Exception):
    """A ``process`` child exited without recording the run's outcome."""
