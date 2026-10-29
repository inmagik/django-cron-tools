from contextlib import contextmanager

import sentry_sdk


@contextmanager
def run_scope(run):
    """Execute ``run`` in its own Sentry scope, tagged with the run's identity.

    Every event captured inside, including the library's own ERROR log records
    that Sentry's logging integration captures, carries these tags (SPEC §10.3).
    """
    with sentry_sdk.isolation_scope() as scope:
        scope.set_tag("cron.job_type", run.job_type)
        if run.job_id is not None:  # None for ad-hoc runs
            scope.set_tag("cron.job_id", str(run.job_id))
        scope.set_tag("cron.run_id", str(run.pk))
        scope.set_tag("cron.trigger", str(run.trigger))
        scope.set_context(
            "cron_job",
            {
                "schedule": _schedule(run.job),
                "attempt": run.attempt,
                "kwargs": run.kwargs,
            },
        )
        yield


def _schedule(job):
    """The job's cron expression, or its ``run_at`` for a one-shot job."""
    if job is None:
        return None
    if job.cron_expression is not None:
        return job.cron_expression
    return job.run_at.isoformat()
