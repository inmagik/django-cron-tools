"""Signals sent as runs start and end (SPEC §10.1).

The sender is the JobRun class, and ``job`` is None for ad-hoc runs. They are
sent with ``send_robust``, so a receiver that raises cannot change the run's
outcome: Django logs its error under ``django.dispatch``.
"""

from django.dispatch import Signal

# job, run: sent right before the handler is invoked.
job_started = Signal()

# job, run, result: sent once success has been recorded. ``result`` is the
# handler's return value, before it is stored (SPEC §5.5).
job_succeeded = Signal()

# job, run, exception: sent once failure has been recorded. ``exception`` is
# the handler's own, or a library exception (SPEC §9.5).
job_failed = Signal()
