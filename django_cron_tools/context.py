"""What a handler knows about the run it serves (SPEC §5.3)."""

import copy
import logging
from dataclasses import dataclass
from datetime import datetime

from .models import Job, JobRun


@dataclass(frozen=True)
class RunContext:
    job: Job | None
    run: JobRun
    job_type: str
    kwargs: dict
    scheduled_for: datetime | None
    attempt: int
    trigger: str
    logger: logging.LoggerAdapter

    @classmethod
    def for_run(cls, run):
        return cls(
            job=run.job,
            run=run,
            job_type=run.job_type,
            kwargs=copy.deepcopy(run.kwargs),
            scheduled_for=run.scheduled_for,
            attempt=run.attempt,
            trigger=run.trigger,
            logger=_RunLogger(
                logging.getLogger(f"django_cron_tools.handlers.{run.job_type}"),
                log_extra(run),
            ),
        )


def log_extra(run):
    """The ``extra`` of every log record about ``run`` (SPEC §5.3, §10.2)."""
    return {"job_id": run.job_id, "job_type": run.job_type, "run_id": run.pk}


class _RunLogger(logging.LoggerAdapter):
    """Adds the run's fields to the ``extra`` of each call, instead of replacing it.

    ``LoggerAdapter(merge_extra=True)`` does this from Python 3.13 on.
    """

    def process(self, msg, kwargs):
        kwargs["extra"] = {**kwargs.get("extra", {}), **self.extra}
        return msg, kwargs
